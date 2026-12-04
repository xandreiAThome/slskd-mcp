"""slskd-mcp: MCP server for finding, tagging, and filing Releases from Soulseek."""

from __future__ import annotations

from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _package_version


def version() -> str:
    """Return the installed package version from pyproject.toml metadata."""
    try:
        return _package_version("slskd-mcp")
    except PackageNotFoundError:
        return "0.0.0"
