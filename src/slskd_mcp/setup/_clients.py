"""MCP client detection and registration for `slskd-mcp setup`."""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tomllib
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol, cast

from slskd_mcp.setup._io import SetupIO

SERVER_NAME = "slskd-mcp"


@dataclass(frozen=True)
class CommandResult:
    """Outcome of running a client CLI command."""

    returncode: int
    stdout: str = ""
    stderr: str = ""


class ClientRegistrar(Protocol):
    async def __call__(
        self,
        *,
        config_path: Path,
        is_default_config: bool,
        io: SetupIO,
    ) -> Sequence[str] | None: ...


@dataclass(frozen=True)
class _LaunchCommand:
    """Resolved command and arguments for launching `slskd-mcp`."""

    command: str
    args: tuple[str, ...]


@dataclass(frozen=True)
class _ClientSpec:
    name: str
    cli_binary: str | None
    config_path: Path
    detect_dirs: tuple[Path, ...]
    format_kind: Literal["json", "jsonc", "toml"]
    section_key: str
    entry_style: Literal["standard", "vscode", "opencode", "codex"]


def _default_run_cmd(cmd: Sequence[str]) -> CommandResult:
    try:
        proc = subprocess.run(
            list(cmd),
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        return CommandResult(returncode=1, stderr=str(exc))
    return CommandResult(returncode=proc.returncode, stdout=proc.stdout, stderr=proc.stderr)


def _is_uvx_env(argv0: str, executable: str) -> bool:
    for raw in (argv0, executable):
        norm = raw.replace("\\", "/").lower()
        if "/uv/archive-v0/" in norm or "/uv/environments-v2/" in norm or "/.cache/uv/" in norm:
            return True
    return Path(argv0).name.lower() == "uvx"


def _launch_command(
    *,
    config_path: Path,
    is_default_config: bool,
    which: Callable[[str], str | None],
    argv0: str,
    executable: str,
) -> _LaunchCommand:
    """Mirror how `slskd-mcp setup` was launched, adding `--config` only when non-default."""
    if _is_uvx_env(argv0, executable):
        command = "uvx"
        args = [SERVER_NAME]
    else:
        found = which(SERVER_NAME)
        if argv0 and ("/" in argv0 or "\\" in argv0):
            command = str(Path(argv0).resolve())
        elif found:
            command = str(Path(found).resolve())
        else:
            command = SERVER_NAME
        args = []

    if not is_default_config:
        args.extend(["--config", str(config_path)])
    return _LaunchCommand(command=command, args=tuple(args))


def _client_specs(home: Path, platform: str, appdata: Path | None) -> list[_ClientSpec]:
    roaming = appdata if appdata is not None else home / "AppData" / "Roaming"

    if platform == "darwin":
        claude_desktop_cfg = (
            home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
        )
        vscode_cfg = home / "Library" / "Application Support" / "Code" / "User" / "mcp.json"
    elif platform == "win32":
        claude_desktop_cfg = roaming / "Claude" / "claude_desktop_config.json"
        vscode_cfg = roaming / "Code" / "User" / "mcp.json"
    else:
        claude_desktop_cfg = home / ".config" / "Claude" / "claude_desktop_config.json"
        vscode_cfg = home / ".config" / "Code" / "User" / "mcp.json"

    opencode_dir = home / ".config" / "opencode"
    opencode_jsonc = opencode_dir / "opencode.jsonc"
    opencode_json = opencode_dir / "opencode.json"
    opencode_cfg = opencode_jsonc if opencode_jsonc.exists() else opencode_json

    return [
        _ClientSpec(
            name="Claude Code",
            cli_binary="claude",
            config_path=home / ".claude.json",
            detect_dirs=(home / ".claude",),
            format_kind="json",
            section_key="mcpServers",
            entry_style="standard",
        ),
        _ClientSpec(
            name="Claude Desktop",
            cli_binary=None,
            config_path=claude_desktop_cfg,
            detect_dirs=(claude_desktop_cfg.parent,),
            format_kind="json",
            section_key="mcpServers",
            entry_style="standard",
        ),
        _ClientSpec(
            name="VS Code",
            cli_binary="code",
            config_path=vscode_cfg,
            detect_dirs=(vscode_cfg.parent,),
            format_kind="jsonc",
            section_key="servers",
            entry_style="vscode",
        ),
        _ClientSpec(
            name="Cursor",
            cli_binary=None,
            config_path=home / ".cursor" / "mcp.json",
            detect_dirs=(home / ".cursor",),
            format_kind="jsonc",
            section_key="mcpServers",
            entry_style="standard",
        ),
        _ClientSpec(
            name="Windsurf",
            cli_binary=None,
            config_path=home / ".codeium" / "windsurf" / "mcp_config.json",
            detect_dirs=(home / ".codeium" / "windsurf",),
            format_kind="json",
            section_key="mcpServers",
            entry_style="standard",
        ),
        _ClientSpec(
            name="Codex",
            cli_binary="codex",
            config_path=home / ".codex" / "config.toml",
            detect_dirs=(home / ".codex",),
            format_kind="toml",
            section_key="mcp_servers",
            entry_style="codex",
        ),
        _ClientSpec(
            name="Gemini CLI",
            cli_binary="gemini",
            config_path=home / ".gemini" / "settings.json",
            detect_dirs=(home / ".gemini",),
            format_kind="json",
            section_key="mcpServers",
            entry_style="standard",
        ),
        _ClientSpec(
            name="opencode",
            cli_binary=None,
            config_path=opencode_cfg,
            detect_dirs=(opencode_dir,),
            format_kind="jsonc",
            section_key="mcp",
            entry_style="opencode",
        ),
    ]


def _is_detected(spec: _ClientSpec, which: Callable[[str], str | None]) -> bool:
    if spec.cli_binary and which(spec.cli_binary) is not None:
        return True
    if spec.config_path.exists():
        return True
    return any(d.is_dir() for d in spec.detect_dirs)


def _is_registered(spec: _ClientSpec) -> bool:
    if not spec.config_path.exists():
        return False
    try:
        text = spec.config_path.read_text(encoding="utf-8")
        if spec.format_kind == "toml":
            data: object = tomllib.loads(text)
        else:
            data = json.loads(_strip_jsonc(text))
    except (OSError, ValueError, json.JSONDecodeError, tomllib.TOMLDecodeError):
        return False
    if not isinstance(data, dict):
        return False
    root = cast(dict[str, object], data)
    section = root.get(spec.section_key)
    return isinstance(section, dict) and SERVER_NAME in section


def _cli_commands(
    spec: _ClientSpec,
    launch: _LaunchCommand,
) -> tuple[list[str] | None, list[str]]:
    """Return `(remove_cmd, add_cmd)` for CLI-capable clients."""
    if spec.cli_binary == "claude":
        return (
            ["claude", "mcp", "remove", "--scope", "user", SERVER_NAME],
            [
                "claude",
                "mcp",
                "add",
                "--scope",
                "user",
                SERVER_NAME,
                "--",
                launch.command,
                *launch.args,
            ],
        )
    if spec.cli_binary == "code":
        payload = {
            "name": SERVER_NAME,
            "type": "stdio",
            "command": launch.command,
            "args": list(launch.args),
        }
        return (
            None,
            ["code", "--add-mcp", json.dumps(payload, separators=(",", ":"))],
        )
    if spec.cli_binary == "codex":
        return (
            ["codex", "mcp", "remove", SERVER_NAME],
            ["codex", "mcp", "add", SERVER_NAME, "--", launch.command, *launch.args],
        )
    if spec.cli_binary == "gemini":
        return (
            ["gemini", "mcp", "remove", "--scope", "user", SERVER_NAME],
            [
                "gemini",
                "mcp",
                "add",
                "--scope",
                "user",
                SERVER_NAME,
                "--",
                launch.command,
                *launch.args,
            ],
        )
    raise ValueError(f"Unsupported CLI client: {spec.name}")


def _entry_dict(spec: _ClientSpec, launch: _LaunchCommand) -> dict[str, object]:
    if spec.entry_style == "vscode":
        return {"type": "stdio", "command": launch.command, "args": list(launch.args)}
    if spec.entry_style == "opencode":
        return {"type": "local", "command": [launch.command, *launch.args]}
    return {"command": launch.command, "args": list(launch.args)}


def _snippet_text(spec: _ClientSpec, launch: _LaunchCommand) -> str:
    if spec.format_kind == "toml":
        args_toml = ", ".join(json.dumps(a) for a in launch.args)
        return (
            f"[{spec.section_key}.{SERVER_NAME}]\n"
            f"command = {json.dumps(launch.command)}\n"
            f"args = [{args_toml}]"
        )
    payload = {spec.section_key: {SERVER_NAME: _entry_dict(spec, launch)}}
    return json.dumps(payload, indent=2)


# ---------------------------------------------------------------------------
# Surgical JSON / JSONC comment-preserving merger
# ---------------------------------------------------------------------------


def _strip_jsonc(text: str) -> str:
    """Strip `//` and `/* */` comments and trailing commas for `json.loads` validation."""
    out: list[str] = []
    i = 0
    n = len(text)
    in_string = False
    while i < n:
        ch = text[i]
        if in_string:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                i += 1
                out.append(text[i])
            elif ch == '"':
                in_string = False
            i += 1
            continue
        if ch == '"':
            in_string = True
            out.append(ch)
            i += 1
        elif ch == "/" and i + 1 < n and text[i + 1] == "/":
            i += 2
            while i < n and text[i] != "\n":
                i += 1
        elif ch == "/" and i + 1 < n and text[i + 1] == "*":
            i += 2
            while i + 1 < n and not (text[i] == "*" and text[i + 1] == "/"):
                i += 1
            i += 2
        else:
            out.append(ch)
            i += 1
    no_comments = "".join(out)
    return re.sub(r",(\s*[}\]])", r"\1", no_comments)


def _skip_ws_and_comments(text: str, pos: int) -> int:
    n = len(text)
    while pos < n:
        ch = text[pos]
        if ch in " \t\r\n":
            pos += 1
        elif ch == "/" and pos + 1 < n and text[pos + 1] == "/":
            pos += 2
            while pos < n and text[pos] != "\n":
                pos += 1
        elif ch == "/" and pos + 1 < n and text[pos + 1] == "*":
            pos += 2
            while pos + 1 < n and not (text[pos] == "*" and text[pos + 1] == "/"):
                pos += 1
            if pos + 1 >= n:
                raise ValueError("Unterminated block comment")
            pos += 2
        else:
            break
    return pos


def _scan_string(text: str, pos: int) -> tuple[str, int]:
    """Scan a JSON string starting at `pos` (`"`). Return `(decoded, end_pos)`."""
    n = len(text)
    if pos >= n or text[pos] != '"':
        raise ValueError("Expected JSON string")
    i = pos + 1
    while i < n:
        ch = text[i]
        if ch == "\\":
            i += 2
        elif ch == '"':
            raw = text[pos : i + 1]
            decoded = json.loads(raw)
            if not isinstance(decoded, str):
                raise ValueError("Expected string token")
            return decoded, i + 1
        else:
            i += 1
    raise ValueError("Unterminated JSON string")


def _scan_value(text: str, pos: int) -> int:
    """Scan any JSON value starting at `pos` and return its end index."""
    pos = _skip_ws_and_comments(text, pos)
    n = len(text)
    if pos >= n:
        raise ValueError("Unexpected end of JSON")
    ch = text[pos]
    if ch == '"':
        _, end = _scan_string(text, pos)
        return end
    if ch in "{[":
        close = "}" if ch == "{" else "]"
        depth = 0
        i = pos
        while i < n:
            c = text[i]
            if c == '"':
                _, i = _scan_string(text, i)
            elif c == "/" and i + 1 < n and text[i + 1] in "/*":
                i = _skip_ws_and_comments(text, i)
            elif c == ch:
                depth += 1
                i += 1
            elif c == close:
                depth -= 1
                i += 1
                if depth == 0:
                    return i
            else:
                i += 1
        raise ValueError(f"Unterminated {ch}")
    i = pos
    while i < n and text[i] not in " \t\r\n,}]/":
        i += 1
    return i


def _parse_object_members(text: str, obj_start: int) -> tuple[dict[str, tuple[int, int]], int]:
    """Return `(members, obj_end)` where `members[key] = (val_start, val_end)`."""
    if text[obj_start] != "{":
        raise ValueError("Expected '{'")
    members: dict[str, tuple[int, int]] = {}
    pos = _skip_ws_and_comments(text, obj_start + 1)
    n = len(text)
    while pos < n:
        if text[pos] == "}":
            return members, pos + 1
        key, pos = _scan_string(text, pos)
        pos = _skip_ws_and_comments(text, pos)
        if pos >= n or text[pos] != ":":
            raise ValueError("Expected ':' after object key")
        val_start = _skip_ws_and_comments(text, pos + 1)
        val_end = _scan_value(text, val_start)
        members[key] = (val_start, val_end)
        pos = _skip_ws_and_comments(text, val_end)
        if pos < n and text[pos] == ",":
            pos = _skip_ws_and_comments(text, pos + 1)
        elif pos < n and text[pos] == "}":
            return members, pos + 1
        else:
            raise ValueError("Expected ',' or '}' in object")
    raise ValueError("Unterminated object")


def _indent_json(value: object, base_indent: str) -> str:
    rendered = json.dumps(value, indent=2)
    lines = rendered.splitlines()
    if len(lines) <= 1:
        return rendered
    return lines[0] + "\n" + "\n".join(base_indent + line for line in lines[1:])


def _insert_into_object(
    text: str,
    obj_start: int,
    obj_end: int,
    key: str,
    value: object,
    indent: str,
) -> str:
    """Insert `"key": <value>` before the closing `}` at `obj_end - 1`."""
    close_idx = obj_end - 1
    inner = text[obj_start + 1 : close_idx]
    stripped_inner = _strip_jsonc(inner).strip()
    rendered_val = _indent_json(value, indent)
    prop = f"{indent}{json.dumps(key)}: {rendered_val}"

    if not stripped_inner:
        return text[: obj_start + 1] + "\n" + prop + "\n" + indent[:-2] + text[close_idx:]

    # Insert any missing comma right after the last value token so trailing comments stay intact.
    members, _ = _parse_object_members(text, obj_start)
    last_val_end = max(end for _, end in members.values())
    after_last = _skip_ws_and_comments(text, last_val_end)
    has_trailing_comma = after_last < close_idx and text[after_last] == ","

    prefix = text[:last_val_end]
    middle = text[last_val_end:close_idx]
    suffix = text[close_idx:]
    if not has_trailing_comma:
        prefix = prefix + ","
    if not middle.endswith("\n"):
        middle = middle + "\n"
    closing_indent = indent[:-2] if len(indent) >= 2 else ""
    return f"{prefix}{middle}{prop}\n{closing_indent}{suffix}"


def _merge_jsonc(
    text: str,
    section_key: str,
    entry_key: str,
    entry_value: dict[str, object],
) -> str:
    """Merge `section_key.entry_key = entry_value` into JSON/JSONC, preserving comments."""
    if not text.strip():
        return json.dumps({section_key: {entry_key: entry_value}}, indent=2) + "\n"

    # Validate original text is valid JSONC and root is an object.
    parsed = json.loads(_strip_jsonc(text))
    if not isinstance(parsed, dict):
        raise ValueError("Root JSON value is not an object")

    root_start = _skip_ws_and_comments(text, 0)
    root_members, root_end = _parse_object_members(text, root_start)

    if section_key in root_members:
        sec_start, sec_end = root_members[section_key]
        if text[sec_start] != "{":
            raise ValueError(f"Section {section_key!r} is not a JSON object")
        sec_members, _ = _parse_object_members(text, sec_start)
        if entry_key in sec_members:
            val_start, val_end = sec_members[entry_key]
            rendered = _indent_json(entry_value, "    ")
            merged = text[:val_start] + rendered + text[val_end:]
        else:
            merged = _insert_into_object(text, sec_start, sec_end, entry_key, entry_value, "    ")
    else:
        merged = _insert_into_object(
            text,
            root_start,
            root_end,
            section_key,
            {entry_key: entry_value},
            "  ",
        )

    # Validate merged output parses cleanly before returning.
    json.loads(_strip_jsonc(merged))
    return merged


def _write_jsonc_config(
    spec: _ClientSpec,
    launch: _LaunchCommand,
) -> None:
    path = spec.config_path
    existing = path.read_text(encoding="utf-8") if path.exists() else ""
    merged = _merge_jsonc(existing, spec.section_key, SERVER_NAME, _entry_dict(spec, launch))
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        backup = Path(f"{path}.bak")
        shutil.copy2(path, backup)
    path.write_text(merged, encoding="utf-8")


async def _register_one(
    spec: _ClientSpec,
    *,
    launch: _LaunchCommand,
    io: SetupIO,
    which: Callable[[str], str | None],
    run_cmd: Callable[[Sequence[str]], CommandResult],
) -> bool:
    use_cli = spec.cli_binary is not None and which(spec.cli_binary) is not None

    if use_cli:
        remove_cmd, add_cmd = _cli_commands(spec, launch)
        io.say(f"\n{spec.name}: will run:")
        io.say(f"  {shlex.join(add_cmd)}")
        if not await io.confirm(f"Register {SERVER_NAME} in {spec.name}?", default=True):
            return False
        if remove_cmd is not None:
            run_cmd(remove_cmd)
        result = run_cmd(add_cmd)
        if result.returncode == 0:
            io.say(f"Registered {SERVER_NAME} in {spec.name}.")
            return True
        io.say(f"{spec.name} CLI failed (exit {result.returncode}); falling back.")

    snippet = _snippet_text(spec, launch)
    if spec.format_kind not in ("json", "jsonc"):
        io.say(f"\n{spec.name}: add this to {spec.config_path}:")
        io.say(snippet)
        return False

    io.say(f"\n{spec.name}: will update {spec.config_path} with:")
    io.say(snippet)
    prompt = (
        f"Update {spec.config_path} instead?"
        if use_cli
        else f"Register {SERVER_NAME} in {spec.name}?"
    )
    if not await io.confirm(prompt, default=True):
        return False

    try:
        _write_jsonc_config(spec, launch)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        io.say(f"Could not merge into {spec.config_path} ({exc}). Add this snippet manually:")
        io.say(snippet)
        return False
    io.say(f"Updated {spec.config_path}.")
    return True


async def default_register_clients(
    *,
    config_path: Path,
    is_default_config: bool,
    io: SetupIO,
    home: Path | None = None,
    platform: str | None = None,
    appdata: Path | None = None,
    which: Callable[[str], str | None] | None = None,
    run_cmd: Callable[[Sequence[str]], CommandResult] | None = None,
    argv0: str | None = None,
    executable: str | None = None,
) -> list[str]:
    """Detect installed MCP clients and register `slskd-mcp` into each confirmed one."""
    resolved_home = home if home is not None else Path.home()
    resolved_platform = platform if platform is not None else sys.platform
    resolved_appdata = (
        appdata
        if appdata is not None
        else (Path(os.environ["APPDATA"]) if "APPDATA" in os.environ else None)
    )
    resolved_which = which if which is not None else shutil.which
    resolved_run = run_cmd if run_cmd is not None else _default_run_cmd
    resolved_argv0 = argv0 if argv0 is not None else (sys.argv[0] if sys.argv else SERVER_NAME)
    resolved_executable = executable if executable is not None else sys.executable

    launch = _launch_command(
        config_path=config_path,
        is_default_config=is_default_config,
        which=resolved_which,
        argv0=resolved_argv0,
        executable=resolved_executable,
    )

    specs = _client_specs(resolved_home, resolved_platform, resolved_appdata)
    detected = [s for s in specs if _is_detected(s, resolved_which)]
    if not detected:
        io.say("No supported MCP clients detected.")
        return []

    choices: list[str] = []
    defaults: list[str] = []
    label_to_spec: dict[str, _ClientSpec] = {}
    for spec in detected:
        registered = _is_registered(spec)
        label = f"{spec.name} (already registered)" if registered else spec.name
        choices.append(label)
        label_to_spec[label] = spec
        if registered:
            defaults.append(label)

    selected_labels = await io.checkbox(
        "Select MCP clients to register slskd-mcp in",
        choices,
        default=defaults,
    )
    applied: list[str] = []
    for label in selected_labels:
        spec = label_to_spec.get(label)
        if spec is None:
            continue
        if await _register_one(
            spec,
            launch=launch,
            io=io,
            which=resolved_which,
            run_cmd=resolved_run,
        ):
            applied.append(spec.name)
    return applied
