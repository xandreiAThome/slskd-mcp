"""The server's one write to the config file: the Layout, through tomlkit, keeping comments."""

from __future__ import annotations

import contextlib
import os
import tempfile
from pathlib import Path

import tomlkit
import tomlkit.items
from tomlkit.exceptions import ParseError
from tomlkit.items import Table

from slskd_mcp.config._load import load
from slskd_mcp.domain import Layout
from slskd_mcp.errors import ConfigError


def write_layout(path: Path, layout: Layout, custom_format: str | None = None) -> None:
    """Set `layout` (and, for `custom`, `[layout_custom].format`) in the config at `path`.

    Everything else in the file, comments included, is kept as written. The result is
    validated as a whole before it replaces the file, so a write never leaves a config that
    won't load; the file's mode is kept. Raises ConfigError instead of writing.
    """
    file = str(path)
    if layout is Layout.CUSTOM and not (custom_format or "").strip():
        raise ConfigError(
            "the custom Layout needs a beets path format", file=file, key="layout_custom.format"
        )
    try:
        doc = tomlkit.parse(path.read_text(encoding="utf-8"))
    except OSError as e:
        raise ConfigError(f"can't read the config file: {e.strerror}", file=file) from e
    except ParseError as e:
        raise ConfigError(f"not valid TOML: {e}", file=file) from e

    doc["layout"] = _literal(layout.value)
    if layout is Layout.CUSTOM:
        assert custom_format is not None
        if "layout_custom" not in doc or not isinstance(doc["layout_custom"], Table):
            doc["layout_custom"] = tomlkit.table()
        section = doc["layout_custom"]
        assert isinstance(section, Table)
        section["format"] = _literal(custom_format)

    _replace_validated(path, tomlkit.dumps(doc))  # pyright: ignore[reportUnknownMemberType]


def _literal(value: str) -> tomlkit.items.String:
    """A single-quoted literal string, as the config's docs write paths and formats."""
    if "'" in value or "\n" in value:
        return tomlkit.string(value)
    return tomlkit.string(value, literal=True)


def _replace_validated(path: Path, text: str) -> None:
    """Write `text` beside `path`, load it as the server would, then swap it in atomically."""
    mode = path.stat().st_mode
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    temp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            out.write(text)
        os.chmod(temp, mode)
        loaded = load(temp)
        if isinstance(loaded, ConfigError):
            raise ConfigError(loaded.problem, file=str(path), key=loaded.key)
        os.replace(temp, path)
    finally:
        with contextlib.suppress(FileNotFoundError):
            temp.unlink()
