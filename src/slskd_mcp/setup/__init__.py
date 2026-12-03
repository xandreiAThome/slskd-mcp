"""Interactive `slskd-mcp setup` wizard and `--template` writer."""

from __future__ import annotations

import contextlib
import os
import tempfile
from pathlib import Path

from slskd_mcp.config import CONFIG_TEMPLATE
from slskd_mcp.setup._clients import ClientRegistrar, CommandResult, default_register_clients
from slskd_mcp.setup._io import ConsoleIO, SetupIO
from slskd_mcp.setup._wizard import (
    QUALITY_PRESETS,
    SlskdSetupPort,
    SubsonicSetupPort,
    run_setup,
)


def write_template(path: Path) -> None:
    """Write the full commented config template to `path` with mode 0600."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    temp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            out.write(CONFIG_TEMPLATE)
        os.chmod(temp, 0o600)
        os.replace(temp, path)
    finally:
        with contextlib.suppress(FileNotFoundError):
            temp.unlink()


__all__ = [
    "QUALITY_PRESETS",
    "ClientRegistrar",
    "CommandResult",
    "ConsoleIO",
    "SetupIO",
    "SlskdSetupPort",
    "SubsonicSetupPort",
    "default_register_clients",
    "run_setup",
    "write_template",
]
