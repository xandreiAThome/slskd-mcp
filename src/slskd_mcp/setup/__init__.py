"""Interactive `slskd-mcp setup` wizard and `--template` writer."""

from __future__ import annotations

from pathlib import Path

from slskd_mcp.config import CONFIG_TEMPLATE
from slskd_mcp.setup._clients import ClientRegistrar, CommandResult, default_register_clients
from slskd_mcp.setup._io import ConsoleIO, SetupIO, atomic_write_0600
from slskd_mcp.setup._wizard import (
    QUALITY_PRESETS,
    SlskdSetupPort,
    SubsonicSetupPort,
    run_setup,
)


def write_template(path: Path) -> None:
    """Write the full commented config template to `path` with mode 0600."""
    atomic_write_0600(path, CONFIG_TEMPLATE)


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
