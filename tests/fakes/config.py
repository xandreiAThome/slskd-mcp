"""Config files shared by config, watcher and tool tests."""

from __future__ import annotations

import os
from pathlib import Path

MINIMAL = """
[slskd]
url = 'http://slskd.lan:5030'
api_key = 'from-file'

[paths]
slskd_downloads = '/music/unsorted'
library = '/music/library'

[opensubsonic]
url = 'http://navidrome.lan:4533'
user = 'listener'
password = 'subsonic-pass'
"""
"""The fewest keys a config that loads needs."""

CONFIG_ENV = (
    "SLSKD_API_KEY",
    "SLSKD_MCP_CONFIG",
    "OPENSUBSONIC_PASSWORD",
    "OPENSUBSONIC_TOKEN",
    "DISCOGS_TOKEN",
)
"""Env vars that change what a config loads to; tests clear them."""


def save_config(path: Path, text: str) -> None:
    """Write the config and move its mtime on, as an editor saving it later would."""
    before = path.stat().st_mtime_ns if path.exists() else 0
    path.write_text(text)
    later = before + 1_000_000_000
    os.utime(path, ns=(later, later))
