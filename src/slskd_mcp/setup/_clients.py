"""Client registration hook for `slskd-mcp setup` (implemented in ticket #50)."""

from __future__ import annotations

from pathlib import Path
from typing import Protocol

from slskd_mcp.setup._io import SetupIO


class ClientRegistrar(Protocol):
    def __call__(
        self,
        *,
        config_path: Path,
        is_default_config: bool,
        io: SetupIO,
    ) -> None: ...


def default_register_clients(
    *,
    config_path: Path,
    is_default_config: bool,
    io: SetupIO,
) -> None:
    """No-op stub; ticket #50 replaces this with MCP client detection and registration."""
    del config_path, is_default_config, io
