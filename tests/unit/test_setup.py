"""Tests for `slskd-mcp setup` wizard and `--template`."""

from __future__ import annotations

import stat
from pathlib import Path

import pytest

from slskd_mcp.__main__ import main
from slskd_mcp.clients.slskd import Access
from slskd_mcp.config import CONFIG_TEMPLATE, load
from slskd_mcp.domain import QualityTier
from slskd_mcp.errors import AuthRejected
from slskd_mcp.setup import run_setup, write_template
from tests.fakes.clock import FakeClock
from tests.fakes.setup import FakeSetupIO
from tests.fakes.slskd import FakeSlskd
from tests.fakes.subsonic import FakeSubsonic


async def _noop_registrar(*, config_path: Path, is_default_config: bool, io: object) -> None:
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

    async def registrar(*, config_path: Path, is_default_config: bool, io: object) -> None:
        del io
        hook_calls.append((config_path, is_default_config))

    io = FakeSetupIO(
        answers=[
            "http://localhost:5030",  # slskd URL
            "slskd-secret",  # slskd API key
            "",  # staging_subdir (accept default slskd-mcp)
            "http://localhost:4533",  # OpenSubsonic URL
            "alice",  # OpenSubsonic user
            "sub-secret",  # OpenSubsonic password
        ],
        paths=[
            "",  # downloads path (accept pre-filled from slskd)
            str(library),  # ready path
        ],
        selects=[
            "Username + password",  # OpenSubsonic auth method
            "CD-quality lossless first (default): [flac, flac-24, mp3-320, mp3-v0]",  # Quality
            "Save and finish",  # Summary menu
        ],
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
    assert loaded.paths.ready == str(library)
    assert loaded.opensubsonic.url == "http://localhost:4533"
    assert loaded.opensubsonic.user == "alice"
    assert loaded.opensubsonic.password == "sub-secret"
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
            "slskd-mcp",  # staging_subdir
            "http://localhost:4533",
            "alice",
            "wrong-pw",  # -> auth failed, retry
            "http://localhost:4533",
            "alice",
            "right-pw",  # -> ok
        ],
        paths=[
            str(wrong_downloads),  # -> probe fails
            str(real_downloads),  # -> probe succeeds
            str(real_downloads / "slskd-mcp" / "nested"),  # -> overlaps staging, rejected
            str(library),  # -> ok
        ],
        selects=[
            "Username + password",  # attempt 1
            "Username + password",  # attempt 2
            "Lossless only: [flac, flac-24]",  # Quality
            "Save and finish",  # Summary menu
        ],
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
        "\n"
        "[slskd]\n"
        "# slskd comment\n"
        "url = 'http://localhost:5030'\n"
        "api_key = 'old-key'\n"
        "\n"
        "[paths]\n"
        f"slskd_downloads = '{downloads}'\n"
        "staging_subdir = 'my-staging'\n"
        f"ready = '{library}'\n"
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
        answers=["", "", "", "", "", ""],
        paths=["", ""],
        selects=["", "", ""],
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
            "http://localhost:4533",
            "alice",
            "sub-secret",
            # Advanced answers:
            "discogs-tok",  # Discogs token
            "me@example.com",  # MusicBrainz contact
        ],
        paths=["", str(library)],
        selects=[
            "Username + password",
            "Best available: [flac-24, flac, mp3-320, mp3-v0]",
            "Configure optional settings",
            "Save and finish",
        ],
        confirms=[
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
    assert "Auto-download: yes" in "\n".join(io.lines)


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
            "http://localhost:4533",
            "my-api-token",  # OpenSubsonic API token
        ],
        paths=["", str(library)],
        selects=[
            "API token",
            "CD-quality lossless first (default): [flac, flac-24, mp3-320, mp3-v0]",
            "Save and finish",
        ],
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
            "custom-staging",  # changed staging_subdir -> must re-probe
            "http://localhost:4533",
            "alice",
            "sub-secret",
        ],
        paths=[
            "",  # downloads path (probed with default slskd-mcp)
            str(library),
        ],
        selects=[
            "Username + password",
            "CD-quality lossless first (default): [flac, flac-24, mp3-320, mp3-v0]",
            "Save and finish",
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


@pytest.mark.anyio
async def test_console_io_non_tty_select_checkbox_and_path(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from slskd_mcp.setup import ConsoleIO

    inputs = iter(
        [
            "99",  # invalid select -> re-prompt
            "2",  # valid select -> Beta
            "",  # checkbox -> accept defaults
            "1,3",  # checkbox -> select 1 and 3
            "/tmp/music",  # path
        ]
    )
    monkeypatch.setattr("builtins.input", lambda _prompt="": next(inputs))

    io = ConsoleIO(interactive=False)

    picked = await io.select("Pick one", ["Alpha", "Beta", "Gamma"], default="Alpha")
    assert picked == "Beta"

    checked_default = await io.checkbox("Pick many", ["A", "B", "C"], default=["B"])
    assert checked_default == ["B"]

    checked_custom = await io.checkbox("Pick many", ["A", "B", "C"], default=["B"])
    assert checked_custom == ["A", "C"]

    chosen_path = await io.path("Folder", default="/tmp/default", only_directories=True)
    assert chosen_path == "/tmp/music"
    out = capsys.readouterr().out
    assert "1. Alpha" in out
    assert "2. Beta" in out


@pytest.mark.anyio
async def test_console_io_interactive_questionary_inside_running_event_loop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import questionary
    from prompt_toolkit.input.defaults import create_pipe_input
    from prompt_toolkit.output.base import DummyOutput

    from slskd_mcp.setup import ConsoleIO

    orig_text = questionary.text
    seen_messages: list[str] = []
    io = ConsoleIO(interactive=True)

    def _fake_text(message: str, **kw: object) -> questionary.Question:
        seen_messages.append(message)
        return orig_text(message, input=pipe_in, output=DummyOutput(), **kw)  # type: ignore[arg-type]

    with create_pipe_input() as pipe_in:
        monkeypatch.setattr(questionary, "text", _fake_text)
        pipe_in.send_text("http://localhost:5030\r")
        answer = await io.ask("slskd URL")
        assert answer == "http://localhost:5030"
        assert seen_messages == ["slskd URL:"]

        pipe_in.send_text("\x03")
        with pytest.raises(KeyboardInterrupt):
            await io.ask("slskd URL")


@pytest.mark.anyio
async def test_ctrl_c_cancels_cleanly_without_modifying_config(tmp_path: Path) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    config_path = tmp_path / "config.toml"
    original = "# existing config\n"
    config_path.write_text(original, encoding="utf-8")

    io = FakeSetupIO(answers=["http://localhost:5030"], cancel_at=2)
    code = await run_setup(
        config_path,
        io=io,
        slskd_factory=lambda url, key: FakeSlskd(downloads, FakeClock()),
        subsonic_factory=lambda url, user, pw, tok: FakeSubsonic(),
        register_clients=_noop_registrar,
    )

    assert code == 130
    assert "Setup cancelled; no files were changed." in io.lines
    assert config_path.read_text(encoding="utf-8") == original


@pytest.mark.anyio
async def test_summary_menu_edit_section_and_cancel_without_saving(tmp_path: Path) -> None:
    downloads = tmp_path / "downloads"
    downloads.mkdir()
    library = tmp_path / "library"
    library.mkdir()
    config_path = tmp_path / "config.toml"

    fake_slskd = FakeSlskd(downloads, FakeClock())
    fake_subsonic = FakeSubsonic()

    # Jump back to 4/5 Downloads from summary, change preset, then Cancel without saving
    io = FakeSetupIO(
        answers=[
            "http://localhost:5030",
            "slskd-secret",
            "",  # staging_subdir
            "http://localhost:4533",
            "alice",
            "sub-secret",
        ],
        paths=["", str(library)],
        selects=[
            "Username + password",  # OpenSubsonic auth method
            "CD-quality lossless first (default): [flac, flac-24, mp3-320, mp3-v0]",  # Quality
            "Edit a setting above",  # Summary menu
            "4/5 Downloads",  # Pick section to edit
            "Lossless only: [flac, flac-24]",  # New quality
            "Cancel without saving",  # Summary menu -> cancel
        ],
    )

    code = await run_setup(
        config_path,
        io=io,
        slskd_factory=lambda url, key: fake_slskd,
        subsonic_factory=lambda url, user, pw, tok: fake_subsonic,
        register_clients=_noop_registrar,
    )

    assert code == 130
    assert not config_path.exists()
    assert "Setup cancelled; no files were changed." in io.lines
    output = "\n".join(io.lines)
    assert "1/5 slskd" in output
    assert "2/5 Paths" in output
    assert "3/5 OpenSubsonic" in output
    assert "4/5 Downloads" in output
    assert "5/5 MCP clients" in output
    assert "Auto-download: no" in output
