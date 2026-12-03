"""Reload the config when its file changes, checked at the start of each tool call."""

from __future__ import annotations

from pathlib import Path

from slskd_mcp.config._load import load
from slskd_mcp.config._models import Config
from slskd_mcp.errors import ConfigError

_Stamp = tuple[int, int, int]


class ConfigWatcher:
    """The config as the file says now, read again only when the file changed.

    The file's mtime, size and inode stand for its content: size catches an edit saved within
    the same mtime tick, inode an editor that saves by replacing the file. A broken edit is
    kept and returned until the file changes again; it never falls back to the last good
    config. Secrets set in env are read with the file, so a change to them alone is not seen.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self._stamp: _Stamp | None = None
        self._loaded: Config | ConfigError | None = None

    def current(self) -> Config | ConfigError:
        stamp = self._stat()
        if self._loaded is None or stamp is None or stamp != self._stamp:
            self._loaded = load(self.path)
            self._stamp = stamp
        return self._loaded

    def _stat(self) -> _Stamp | None:
        try:
            st = self.path.stat()
        except OSError:
            return None
        return (st.st_mtime_ns, st.st_size, st.st_ino)
