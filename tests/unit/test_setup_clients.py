"""Tests for MCP client registration in `slskd-mcp setup`."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

import pytest

from slskd_mcp.setup import CommandResult, default_register_clients
from tests.fakes.setup import FakeSetupIO


@pytest.mark.anyio
async def test_claude_code_cli_registration_and_command_mirroring(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    config_path = tmp_path / "custom.toml"
    ran: list[list[str]] = []

    def fake_which(name: str) -> str | None:
        if name == "claude":
            return "/usr/local/bin/claude"
        if name == "slskd-mcp":
            return "/usr/local/bin/slskd-mcp"
        return None

    def fake_run(cmd: Sequence[str]) -> CommandResult:
        ran.append(list(cmd))
        return CommandResult(returncode=0)

    io = FakeSetupIO(checkboxes=[["Claude Code"]], confirms=[True])
    await default_register_clients(
        config_path=config_path,
        is_default_config=False,
        io=io,
        home=home,
        platform="linux",
        which=fake_which,
        run_cmd=fake_run,
        argv0="/usr/local/bin/slskd-mcp",
        executable="/usr/bin/python3",
    )

    assert ran == [
        ["claude", "mcp", "remove", "--scope", "user", "slskd-mcp"],
        [
            "claude",
            "mcp",
            "add",
            "--scope",
            "user",
            "slskd-mcp",
            "--",
            "/usr/local/bin/slskd-mcp",
            "--config",
            str(config_path),
        ],
    ]
    assert any("Claude Code" in p for p in io.prompts)


@pytest.mark.anyio
async def test_uvx_launch_mirrors_uvx_and_omits_default_config(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    ran: list[list[str]] = []

    def fake_which(name: str) -> str | None:
        return "/usr/local/bin/claude" if name == "claude" else None

    def fake_run(cmd: Sequence[str]) -> CommandResult:
        ran.append(list(cmd))
        return CommandResult(returncode=0)

    io = FakeSetupIO(checkboxes=[["Claude Code"]], confirms=[True])
    await default_register_clients(
        config_path=home / ".config/slskd-mcp/config.toml",
        is_default_config=True,
        io=io,
        home=home,
        platform="linux",
        which=fake_which,
        run_cmd=fake_run,
        argv0="/home/user/.cache/uv/archive-v0/abc123/bin/slskd-mcp",
        executable="/home/user/.cache/uv/archive-v0/abc123/bin/python",
    )

    assert ran == [
        ["claude", "mcp", "remove", "--scope", "user", "slskd-mcp"],
        ["claude", "mcp", "add", "--scope", "user", "slskd-mcp", "--", "uvx", "slskd-mcp"],
    ]


@pytest.mark.anyio
async def test_all_cli_clients_vscode_codex_gemini(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    ran: list[list[str]] = []

    def fake_which(name: str) -> str | None:
        if name in {"code", "codex", "gemini"}:
            return f"/usr/bin/{name}"
        return None

    def fake_run(cmd: Sequence[str]) -> CommandResult:
        ran.append(list(cmd))
        return CommandResult(returncode=0)

    io = FakeSetupIO(checkboxes=[["VS Code", "Codex", "Gemini CLI"]], confirms=[True, True, True])
    await default_register_clients(
        config_path=home / "config.toml",
        is_default_config=True,
        io=io,
        home=home,
        platform="linux",
        which=fake_which,
        run_cmd=fake_run,
        argv0="/opt/bin/slskd-mcp",
        executable="/usr/bin/python3",
    )

    assert ran[0][0:2] == ["code", "--add-mcp"]
    vscode_payload = json.loads(ran[0][2])
    assert vscode_payload == {
        "name": "slskd-mcp",
        "type": "stdio",
        "command": "/opt/bin/slskd-mcp",
        "args": [],
    }
    assert "env" not in vscode_payload

    assert ran[1:] == [
        ["codex", "mcp", "remove", "slskd-mcp"],
        ["codex", "mcp", "add", "slskd-mcp", "--", "/opt/bin/slskd-mcp"],
        ["gemini", "mcp", "remove", "--scope", "user", "slskd-mcp"],
        ["gemini", "mcp", "add", "--scope", "user", "slskd-mcp", "--", "/opt/bin/slskd-mcp"],
    ]


@pytest.mark.anyio
async def test_declining_confirmation_makes_no_changes(tmp_path: Path) -> None:
    home = tmp_path / "home"
    cursor_cfg = home / ".cursor" / "mcp.json"
    cursor_cfg.parent.mkdir(parents=True)
    original = '{"mcpServers": {}}\n'
    cursor_cfg.write_text(original, encoding="utf-8")
    ran: list[list[str]] = []

    io = FakeSetupIO(checkboxes=[["Claude Code", "Cursor"]], confirms=[False, False])
    await default_register_clients(
        config_path=home / "config.toml",
        is_default_config=True,
        io=io,
        home=home,
        platform="linux",
        which=lambda name: "/usr/bin/claude" if name == "claude" else None,
        run_cmd=lambda cmd: (ran.append(list(cmd)), CommandResult(0))[1],
        argv0="/opt/bin/slskd-mcp",
        executable="/usr/bin/python3",
    )

    assert ran == []
    assert cursor_cfg.read_text(encoding="utf-8") == original
    assert not Path(f"{cursor_cfg}.bak").exists()  # noqa: ASYNC240


@pytest.mark.anyio
async def test_claude_desktop_cursor_windsurf_merge_backup_and_idempotency(tmp_path: Path) -> None:
    home = tmp_path / "home"
    claude_cfg = home / ".config" / "Claude" / "claude_desktop_config.json"
    cursor_cfg = home / ".cursor" / "mcp.json"
    windsurf_cfg = home / ".codeium" / "windsurf" / "mcp_config.json"
    for p in (claude_cfg, cursor_cfg, windsurf_cfg):
        p.parent.mkdir(parents=True, exist_ok=True)

    original_claude = (
        '{\n  "mcpServers": {\n    "other": {"command": "other-bin", "args": []}\n  }\n}\n'
    )
    claude_cfg.write_text(original_claude, encoding="utf-8")
    cursor_cfg.write_text("{}\n", encoding="utf-8")
    windsurf_cfg.write_text('{"mcpServers": {}}\n', encoding="utf-8")

    # First registration
    io = FakeSetupIO(
        checkboxes=[["Claude Desktop", "Cursor", "Windsurf"]],
        confirms=[True, True, True],
    )
    await default_register_clients(
        config_path=home / "config.toml",
        is_default_config=True,
        io=io,
        home=home,
        platform="linux",
        which=lambda _: None,
        argv0="/opt/bin/slskd-mcp",
        executable="/usr/bin/python3",
    )

    # Backup created with original contents
    assert Path(f"{claude_cfg}.bak").read_text(encoding="utf-8") == original_claude  # noqa: ASYNC240

    for cfg in (claude_cfg, cursor_cfg, windsurf_cfg):
        data = json.loads(cfg.read_text(encoding="utf-8"))
        entry = data["mcpServers"]["slskd-mcp"]
        assert entry == {"command": "/opt/bin/slskd-mcp", "args": []}
        assert "env" not in entry
        assert "environment" not in entry
    assert json.loads(claude_cfg.read_text(encoding="utf-8"))["mcpServers"]["other"] == {
        "command": "other-bin",
        "args": [],
    }

    # Registering a second time with a different --config updates in place without duplicating
    custom_cfg = tmp_path / "alt.toml"
    io2 = FakeSetupIO(confirms=[True, True, True])
    await default_register_clients(
        config_path=custom_cfg,
        is_default_config=False,
        io=io2,
        home=home,
        platform="linux",
        which=lambda _: None,
        argv0="/opt/bin/slskd-mcp",
        executable="/usr/bin/python3",
    )

    text = claude_cfg.read_text(encoding="utf-8")
    assert text.count('"slskd-mcp"') == 1
    data = json.loads(text)
    assert data["mcpServers"]["slskd-mcp"] == {
        "command": "/opt/bin/slskd-mcp",
        "args": ["--config", str(custom_cfg)],
    }


@pytest.mark.anyio
async def test_opencode_jsonc_preserves_comments_and_updates_in_place(tmp_path: Path) -> None:
    home = tmp_path / "home"
    oc_cfg = home / ".config" / "opencode" / "opencode.jsonc"
    oc_cfg.parent.mkdir(parents=True)
    original = (
        "{\n"
        "  // Top-level comment\n"
        '  "theme": "dark",\n'
        "  /* Block comment before mcp */\n"
        '  "mcp": {\n'
        "    // Keep this server\n"
        '    "existing": {\n'
        '      "type": "local",\n'
        '      "command": ["foo"],\n'
        "    },\n"
        "  },\n"
        "}\n"
    )
    oc_cfg.write_text(original, encoding="utf-8")

    io = FakeSetupIO(checkboxes=[["opencode"]], confirms=[True])
    await default_register_clients(
        config_path=home / "config.toml",
        is_default_config=True,
        io=io,
        home=home,
        platform="linux",
        which=lambda _: None,
        argv0="/opt/bin/slskd-mcp",
        executable="/usr/bin/python3",
    )

    merged = oc_cfg.read_text(encoding="utf-8")
    assert "// Top-level comment" in merged
    assert "/* Block comment before mcp */" in merged
    assert "// Keep this server" in merged
    assert '"type": "local"' in merged
    assert '[\n      "/opt/bin/slskd-mcp"\n    ]' in merged or '"/opt/bin/slskd-mcp"' in merged
    assert Path(f"{oc_cfg}.bak").read_text(encoding="utf-8") == original  # noqa: ASYNC240

    # Second run updates in place and keeps comments
    custom_cfg = tmp_path / "custom.toml"
    io2 = FakeSetupIO(confirms=[True])
    await default_register_clients(
        config_path=custom_cfg,
        is_default_config=False,
        io=io2,
        home=home,
        platform="linux",
        which=lambda _: None,
        argv0="/opt/bin/slskd-mcp",
        executable="/usr/bin/python3",
    )
    merged2 = oc_cfg.read_text(encoding="utf-8")
    assert merged2.count('"slskd-mcp"') == 1
    assert "// Top-level comment" in merged2
    assert str(custom_cfg) in merged2
    assert '"env"' not in merged2
    assert '"environment"' not in merged2


@pytest.mark.anyio
async def test_vscode_cli_failure_falls_back_to_jsonc_merge(tmp_path: Path) -> None:
    home = tmp_path / "home"
    vscode_cfg = home / "Library" / "Application Support" / "Code" / "User" / "mcp.json"
    vscode_cfg.parent.mkdir(parents=True)
    vscode_cfg.write_text(
        '{\n  // VS Code MCP servers\n  "servers": {}\n}\n',
        encoding="utf-8",
    )

    io = FakeSetupIO(checkboxes=[["VS Code"]], confirms=[True, True])
    await default_register_clients(
        config_path=home / "config.toml",
        is_default_config=True,
        io=io,
        home=home,
        platform="darwin",
        which=lambda name: "/usr/local/bin/code" if name == "code" else None,
        run_cmd=lambda _: CommandResult(returncode=1, stderr="code failed"),
        argv0="/opt/bin/slskd-mcp",
        executable="/usr/bin/python3",
    )

    merged = vscode_cfg.read_text(encoding="utf-8")
    assert "// VS Code MCP servers" in merged
    assert '"slskd-mcp"' in merged
    assert '"type": "stdio"' in merged
    assert Path(f"{vscode_cfg}.bak").exists()  # noqa: ASYNC240
    assert len(io.prompts) == 3


@pytest.mark.anyio
async def test_cli_fallback_declined_does_not_write_file(tmp_path: Path) -> None:
    home = tmp_path / "home"
    vscode_cfg = home / "Library" / "Application Support" / "Code" / "User" / "mcp.json"
    vscode_cfg.parent.mkdir(parents=True)
    original = '{\n  // VS Code MCP servers\n  "servers": {}\n}\n'
    vscode_cfg.write_text(original, encoding="utf-8")

    io = FakeSetupIO(checkboxes=[["VS Code"]], confirms=[True, False])
    await default_register_clients(
        config_path=home / "config.toml",
        is_default_config=True,
        io=io,
        home=home,
        platform="darwin",
        which=lambda name: "/usr/local/bin/code" if name == "code" else None,
        run_cmd=lambda _: CommandResult(returncode=1, stderr="code failed"),
        argv0="/opt/bin/slskd-mcp",
        executable="/usr/bin/python3",
    )

    assert vscode_cfg.read_text(encoding="utf-8") == original
    assert not Path(f"{vscode_cfg}.bak").exists()  # noqa: ASYNC240
    assert len(io.prompts) == 3


@pytest.mark.anyio
async def test_malformed_jsonc_prints_snippet_without_corrupting_file(tmp_path: Path) -> None:
    home = tmp_path / "home"
    cursor_cfg = home / ".cursor" / "mcp.json"
    cursor_cfg.parent.mkdir(parents=True)
    broken = "{ not valid json !!!"
    cursor_cfg.write_text(broken, encoding="utf-8")

    io = FakeSetupIO(checkboxes=[["Cursor"]], confirms=[True])
    await default_register_clients(
        config_path=home / "config.toml",
        is_default_config=True,
        io=io,
        home=home,
        platform="linux",
        which=lambda _: None,
        argv0="/opt/bin/slskd-mcp",
        executable="/usr/bin/python3",
    )

    assert cursor_cfg.read_text(encoding="utf-8") == broken
    assert not Path(f"{cursor_cfg}.bak").exists()  # noqa: ASYNC240
    output = "\n".join(io.lines)
    assert "slskd-mcp" in output
    assert "manually" in output.lower()


@pytest.mark.anyio
async def test_codex_without_cli_prints_toml_snippet(tmp_path: Path) -> None:
    home = tmp_path / "home"
    (home / ".codex").mkdir(parents=True)

    io = FakeSetupIO(checkboxes=[["Codex"]])
    await default_register_clients(
        config_path=home / "config.toml",
        is_default_config=True,
        io=io,
        home=home,
        platform="linux",
        which=lambda _: None,
        argv0="/opt/bin/slskd-mcp",
        executable="/usr/bin/python3",
    )

    output = "\n".join(io.lines)
    assert "[mcp_servers.slskd-mcp]" in output
    assert 'command = "/opt/bin/slskd-mcp"' in output


@pytest.mark.anyio
async def test_no_clients_detected_says_so(tmp_path: Path) -> None:
    home = tmp_path / "empty-home"
    home.mkdir()
    io = FakeSetupIO()

    await default_register_clients(
        config_path=home / "config.toml",
        is_default_config=True,
        io=io,
        home=home,
        platform="linux",
        which=lambda _: None,
        argv0="/opt/bin/slskd-mcp",
        executable="/usr/bin/python3",
    )

    assert any("no supported" in line.lower() for line in io.lines)


@pytest.mark.anyio
async def test_checkbox_lists_detected_clients_labels_already_registered_and_skips_unselected(
    tmp_path: Path,
) -> None:
    home = tmp_path / "home"
    cursor_cfg = home / ".cursor" / "mcp.json"
    cursor_cfg.parent.mkdir(parents=True)
    cursor_cfg.write_text(
        '{"mcpServers": {"slskd-mcp": {"command": "/old/slskd-mcp", "args": []}}}\n',
        encoding="utf-8",
    )
    windsurf_cfg = home / ".codeium" / "windsurf" / "mcp_config.json"
    windsurf_cfg.parent.mkdir(parents=True)
    original_windsurf = '{"mcpServers": {}}\n'
    windsurf_cfg.write_text(original_windsurf, encoding="utf-8")

    seen_choices: list[list[str]] = []
    seen_defaults: list[list[str]] = []

    class _RecordingIO(FakeSetupIO):
        async def checkbox(
            self,
            prompt: str,
            choices: Sequence[str],
            *,
            default: Sequence[str] = (),
        ) -> list[str]:
            seen_choices.append(list(choices))
            seen_defaults.append(list(default))
            return await super().checkbox(prompt, choices, default=default)

    # Select only Cursor (default), leave Windsurf unselected
    io = _RecordingIO(checkboxes=[["Cursor (already registered)"]], confirms=[True])
    await default_register_clients(
        config_path=home / "config.toml",
        is_default_config=True,
        io=io,
        home=home,
        platform="linux",
        which=lambda _: None,
        argv0="/opt/bin/slskd-mcp",
        executable="/usr/bin/python3",
    )

    assert seen_choices == [["Cursor (already registered)", "Windsurf"]]
    assert seen_defaults == [["Cursor (already registered)"]]
    # Cursor updated, Windsurf untouched
    assert json.loads(cursor_cfg.read_text(encoding="utf-8"))["mcpServers"]["slskd-mcp"] == {
        "command": "/opt/bin/slskd-mcp",
        "args": [],
    }
    assert windsurf_cfg.read_text(encoding="utf-8") == original_windsurf
