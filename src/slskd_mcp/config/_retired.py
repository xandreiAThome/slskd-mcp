"""Keys a release renamed or removed. The unknown-key error names what replaced them.

A retired key is never accepted as an alias and the config is never rewritten. Entries are
never pruned: someone may upgrade from any older release.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class Retired:
    since: str
    """The release that renamed or removed the key, such as `'0.4'`."""
    replacement: str | None = None
    """The dotted key that replaced it; None when it was removed outright."""

    def problem(self, key: str) -> str:
        if self.replacement is None:
            return f"`{key}` was removed in {self.since}; delete it from your config"
        return f"`{key}` was renamed to `{self.replacement}` in {self.since}; update your config"


RETIRED: Mapping[str, Retired] = {}
"""Dotted key (`'download.shortlist'`) → what became of it. Add an entry whenever a release
renames or removes a key."""
