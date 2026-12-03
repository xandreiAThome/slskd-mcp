"""Tests for `slskd-mcp setup` wizard and `--template`."""

from __future__ import annotations

import stat
from pathlib import Path

import pytest

from slskd_mcp.__main__ import main
from slskd_mcp.clients.slskd import Access
from slskd_mcp.config import CONFIG_TEMPLATE, load
from slskd_mcp.domain import Layout, QualityTier
from slskd_mcp.errors import AuthRejected
from slskd_mcp.setup import run_setup, write_template
from tests.fakes.clock import FakeClock
from tests.fakes.setup import FakeSetupIO
from tests.fakes.slskd import FakeSlskd
from tests.fakes.subsonic import FakeSubsonic


def _noop_registrar(*, config_path: Path, is_default_config: bool, io: object) -> None:
    del config_path, is_default_config, io


def test_write_template_creates_parent_and_sets_mode_0600(tmp_path: Path) -> None:
    target = tmp_path / "nested" / "config.toml"

    write_template(target)

    assert target.read_text(encoding="utf-8") == CONFIG_TEMPLATE
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_cli_setup_template_writes_to_given_path(tmp_path: Path) -> None:
    target = tmp_path / "my-config.toml"

    code = main(["setup", "--template", str(target)])

    assert code == 0
    assert target.read_text(encoding="utf-8") == CONFIG_TEMPLATE
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_cli_setup_template_uses_config_flag_when_no_path_given(tmp_path: Path) -> None:
    target = tmp_path / "flag-config.toml"

    code = main(["--config", str(target), "setup", "--template"])

    assert code == 0
    assert target.read_text(encoding="utf-8") == CONFIG_TEMPLATE
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


@pytest.mark.anyio
async def test_quick_path_writes_valid_config_0600_and_calls_client_hook(tmp_path: Path) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    library = tmp_path / "library"
    library.mkdir()
    config_path = tmp_path / "config.toml"

    fake_slskd = FakeSlskd(downloads, FakeClock())
    fake_subsonic = FakeSubsonic()
    hook_calls: list[tuple[Path, bool]] = []

    def registrar(*, config_path: Path, is_default_config: bool, io: object) -> None:
        del io
        hook_calls.append((config_path, is_default_config))

    io = FakeSetupIO(
        answers=[
            "http://localhost:5030",  # slskd URL
            "slskd-secret",  # slskd API key
            "",  # downloads path (accept pre-filled from slskd)
            "",  # staging_subdir (accept default slskd-mcp)
            str(library),  # library path
            "http://localhost:4533",  # OpenSubsonic URL
            "alice",  # OpenSubsonic user
            "sub-secret",  # OpenSubsonic password
            "1",  # Layout preset 1: genre-artist-album-year
            "2",  # Quality preset 2: CD-quality lossless first (default)
        ],
        confirms=[False],  # Change anything? -> No
    )

    code = await run_setup(
        config_path,
        is_default_config=False,
        io=io,
        slskd_factory=lambda url, key: fake_slskd,
        subsonic_factory=lambda url, user, pw, tok: fake_subsonic,
        register_clients=registrar,
    )

    assert code == 0
    assert stat.S_IMODE(config_path.stat().st_mode) == 0o600
    assert hook_calls == [(config_path, False)]
    assert fake_slskd.probed  # probe file was checked

    loaded = load(config_path)
    assert not isinstance(loaded, Exception)
    assert loaded.slskd.url == "http://localhost:5030"
    assert loaded.slskd.api_key == "slskd-secret"
    assert loaded.paths.slskd_downloads == str(downloads)
    assert loaded.paths.staging_subdir == "slskd-mcp"
    assert loaded.paths.library == str(library)
    assert loaded.opensubsonic.url == "http://localhost:4533"
    assert loaded.opensubsonic.user == "alice"
    assert loaded.opensubsonic.password == "sub-secret"
    assert loaded.layout is Layout.GENRE_ARTIST_ALBUM_YEAR
    assert loaded.download.quality == (
        QualityTier.FLAC,
        QualityTier.FLAC_24,
        QualityTier.MP3_320,
        QualityTier.MP3_V0,
    )


@pytest.mark.anyio
async def test_live_check_retries_for_slskd_probe_overlap_and_subsonic(tmp_path: Path) -> None:
    wrong_downloads = tmp_path / "wrong-downloads"
    wrong_downloads.mkdir()
    real_downloads = tmp_path / "real-downloads"
    real_downloads.mkdir()
    library = tmp_path / "library"
    library.mkdir()
    config_path = tmp_path / "config.toml"

    slskd_attempts = 0

    def slskd_factory(url: str, key: str) -> FakeSlskd:
        nonlocal slskd_attempts
        del url
        slskd_attempts += 1
        fake = FakeSlskd(real_downloads, FakeClock())
        if key == "bad-401":
            fake.access = AuthRejected("slskd", "401: API key not accepted")
        elif key == "readonly":
            fake.access = Access.READ_ONLY
        return fake

    sub_attempts = 0

    def subsonic_factory(url: str, user: str, pw: str, tok: str) -> FakeSubsonic:
        nonlocal sub_attempts
        del url, user, tok
        sub_attempts += 1
        fake = FakeSubsonic()
        if pw == "wrong-pw":
            fake.error = AuthRejected("opensubsonic", "wrong password")
        return fake

    io = FakeSetupIO(
        answers=[
            "http://localhost:5030",
            "bad-401",  # -> 401 retry
            "http://localhost:5030",
            "readonly",  # -> 403 ReadWrite retry
            "http://localhost:5030",
            "good-key",  # -> ok
            str(wrong_downloads),  # -> probe fails
            str(real_downloads),  # -> probe succeeds
            "slskd-mcp",  # staging_subdir
            str(real_downloads / "nested"),  # -> overlaps downloads, rejected
            str(library),  # -> ok
            "http://localhost:4533",
            "alice",
            "wrong-pw",  # -> auth failed, retry
            "http://localhost:4533",
            "alice",
            "right-pw",  # -> ok
            "3",  # artist-album-year
            "3",  # Lossless only
        ],
        confirms=[False],
    )

    code = await run_setup(
        config_path,
        io=io,
        slskd_factory=slskd_factory,
        subsonic_factory=subsonic_factory,
        register_clients=_noop_registrar,
    )

    assert code == 0
    assert slskd_attempts == 3
    assert sub_attempts == 2
    output = "\n".join(io.lines)
    assert "401: key not accepted" in output
    assert "403: needs ReadWrite" in output
    assert "Probe failed" in output
    assert "must not overlap" in output
    assert "OpenSubsonic auth failed" in output

    loaded = load(config_path)
    assert not isinstance(loaded, Exception)
    assert loaded.layout is Layout.ARTIST_ALBUM_YEAR
    assert loaded.download.quality == (QualityTier.FLAC, QualityTier.FLAC_24)


@pytest.mark.anyio
async def test_rerun_preserves_comments_and_untouched_keys_with_mode_0600(tmp_path: Path) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    library = tmp_path / "library"
    library.mkdir()
    config_path = tmp_path / "config.toml"
    config_path.write_text(
        "# Top-level user comment\n"
        "layout = 'artist-album'\n"
        "\n"
        "[slskd]\n"
        "# slskd comment\n"
        "url = 'http://localhost:5030'\n"
        "api_key = 'old-key'\n"
        "\n"
        "[paths]\n"
        f"slskd_downloads = '{downloads}'\n"
        "staging_subdir = 'my-staging'\n"
        f"library = '{library}'\n"
        "\n"
        "[opensubsonic]\n"
        "url = 'http://localhost:4533'\n"
        "user = 'alice'\n"
        "password = 'old-pw'\n"
        "\n"
        "[beets]\n"
        "asciify_paths = true\n",
        encoding="utf-8",
    )
    config_path.chmod(0o644)

    fake_slskd = FakeSlskd(downloads, FakeClock())
    fake_subsonic = FakeSubsonic()

    # Accept all defaults by passing empty strings
    io = FakeSetupIO(
        answers=["", "", "", "", "", "", "", "", "", ""],
        confirms=[False],
    )

    code = await run_setup(
        config_path,
        io=io,
        slskd_factory=lambda url, key: fake_slskd,
        subsonic_factory=lambda url, user, pw, tok: fake_subsonic,
        register_clients=_noop_registrar,
    )

    assert code == 0
    assert stat.S_IMODE(config_path.stat().st_mode) == 0o600
    raw = config_path.read_text(encoding="utf-8")
    assert "# Top-level user comment" in raw
    assert "# slskd comment" in raw
    assert "[beets]" in raw
    assert "asciify_paths = true" in raw

    loaded = load(config_path)
    assert not isinstance(loaded, Exception)
    assert loaded.slskd.api_key == "old-key"
    assert loaded.paths.staging_subdir == "my-staging"
    assert loaded.layout is Layout.ARTIST_ALBUM


@pytest.mark.anyio
async def test_advanced_steps_and_secrets_via_env(tmp_path: Path) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    library = tmp_path / "library"
    library.mkdir()
    config_path = tmp_path / "config.toml"

    fake_slskd = FakeSlskd(downloads, FakeClock())
    fake_subsonic = FakeSubsonic()

    io = FakeSetupIO(
        answers=[
            "http://localhost:5030",
            "slskd-secret",
            "",
            "",
            str(library),
            "http://localhost:4533",
            "alice",
            "sub-secret",
            "1",
            "1",  # Best available
            # Advanced answers:
            "shoegaze=Rock",  # extra genre mapping
            "discogs-tok",  # Discogs token
            "me@example.com",  # MusicBrainz contact
        ],
        confirms=[
            True,  # Change anything? -> Yes
            True,  # auto_download -> True
            True,  # Pass secrets by env -> True
        ],
    )

    code = await run_setup(
        config_path,
        io=io,
        slskd_factory=lambda url, key: fake_slskd,
        subsonic_factory=lambda url, user, pw, tok: fake_subsonic,
        register_clients=_noop_registrar,
    )

    assert code == 0
    assert stat.S_IMODE(config_path.stat().st_mode) == 0o600
    raw = config_path.read_text(encoding="utf-8")
    assert "slskd-secret" not in raw
    assert "sub-secret" not in raw
    assert "discogs-tok" not in raw
    assert "auto_download = true" in raw
    assert 'contact = "me@example.com"' in raw
    assert '"shoegaze"' in raw
    assert '"indie rock"' in raw
    assert "Jazz =" in raw


@pytest.mark.anyio
async def test_subsonic_token_auth_writes_token_and_clears_user_password(tmp_path: Path) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    library = tmp_path / "library"
    library.mkdir()
    config_path = tmp_path / "config.toml"

    fake_slskd = FakeSlskd(downloads, FakeClock())
    seen_creds: list[tuple[str, str, str, str]] = []

    def subsonic_factory(url: str, user: str, pw: str, tok: str) -> FakeSubsonic:
        seen_creds.append((url, user, pw, tok))
        return FakeSubsonic()

    io = FakeSetupIO(
        answers=[
            "http://localhost:5030",
            "slskd-secret",
            "",
            "",
            str(library),
            "http://localhost:4533",
            "",  # blank username -> use API token
            "my-api-token",  # OpenSubsonic API token
            "1",
            "2",
        ],
        confirms=[False],
    )

    code = await run_setup(
        config_path,
        io=io,
        slskd_factory=lambda url, key: fake_slskd,
        subsonic_factory=subsonic_factory,
        register_clients=_noop_registrar,
    )

    assert code == 0
    assert seen_creds == [("http://localhost:4533", "", "", "my-api-token")]
    loaded = load(config_path)
    assert not isinstance(loaded, Exception)
    assert loaded.opensubsonic.token == "my-api-token"
    assert loaded.opensubsonic.user == ""
    assert loaded.opensubsonic.password == ""
    raw = config_path.read_text(encoding="utf-8")
    assert "password" not in raw


@pytest.mark.anyio
async def test_changing_staging_subdir_reprobes_new_folder(tmp_path: Path) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    library = tmp_path / "library"
    library.mkdir()
    config_path = tmp_path / "config.toml"

    fake_slskd = FakeSlskd(downloads, FakeClock())
    fake_subsonic = FakeSubsonic()

    io = FakeSetupIO(
        answers=[
            "http://localhost:5030",
            "slskd-secret",
            "",  # downloads path (probed with default slskd-mcp)
            "custom-staging",  # changed staging_subdir -> must re-probe
            str(library),
            "http://localhost:4533",
            "alice",
            "sub-secret",
            "1",
            "2",
        ],
        confirms=[False],
    )

    code = await run_setup(
        config_path,
        io=io,
        slskd_factory=lambda url, key: fake_slskd,
        subsonic_factory=lambda url, user, pw, tok: fake_subsonic,
        register_clients=_noop_registrar,
    )

    assert code == 0
    probed_subdirs = [subdir for subdir, _ in fake_slskd.probed]
    assert "slskd-mcp" in probed_subdirs
    assert "custom-staging" in probed_subdirs


def test_bare_cli_on_tty_prints_setup_hint(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import sys

    import slskd_mcp.__main__ as cli

    class _FakeApp:
        def start(self) -> None:
            pass

        def close(self) -> None:
            pass

    class _FakeServer:
        def run(self, transport: str) -> None:
            assert transport == "stdio"

    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(cli, "create_app", lambda path: _FakeApp())
    monkeypatch.setattr(cli, "build_server", lambda app: _FakeServer())

    code = main([])

    assert code == 0
    assert "slskd-mcp setup" in capsys.readouterr().err
