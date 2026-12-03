"""The learned genre mappings: a TOML file in the data folder, beside state.db.

```toml
version = 1

[mappings]
"hyperpop" = "Electronic"
```
"""

from __future__ import annotations

import json
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import cast

from slskd_mcp.errors import LearnedGenresTooNew, LearnedGenresUnreadable

FILE_NAME = "learned-genres.toml"
VERSION = 1
"""The newest format this build reads and writes. A missing `version` is read as 1."""


class LearnedGenres:
    """Fits for specific genres the `[genres]` table didn't cover, confirmed by the user.

    A file this build can't read (a newer `version`, or broken) is never overwritten."""

    def __init__(self, path: Path) -> None:
        self.path = path

    @classmethod
    def in_folder(cls, data_folder: Path) -> LearnedGenres:
        return cls(data_folder / FILE_NAME)

    def read(self) -> dict[str, str]:
        """Specific genre → Top-level genre. Raises LearnedGenresTooNew for a newer `version`,
        LearnedGenresUnreadable for a file that can't be read."""
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        except OSError as e:
            raise LearnedGenresUnreadable(f"{self.path} can't be read: {e.strerror or e}") from e
        try:
            data = tomllib.loads(text)
        except tomllib.TOMLDecodeError as e:
            raise LearnedGenresUnreadable(f"{self.path} is not valid TOML: {e}") from e
        version = data.get("version", 1)
        if isinstance(version, bool) or not isinstance(version, int):
            raise LearnedGenresUnreadable(f"{self.path}: `version` is not a whole number")
        if version > VERSION:
            raise LearnedGenresTooNew(version)
        mappings: object = data.get("mappings", {})
        if not isinstance(mappings, dict):
            raise LearnedGenresUnreadable(f"{self.path}: `mappings` is not a table")
        table = cast(dict[str, object], mappings)
        return {k: v for k, v in table.items() if isinstance(v, str)}

    def remember(self, fits: Mapping[str, str]) -> None:
        """Add `fits` to the file, unless it can't be read: then nothing is written."""
        if not fits:
            return
        try:
            learned = self.read()
        except LearnedGenresUnreadable:
            return
        learned.update(fits)
        lines = [f"version = {VERSION}", "", "[mappings]"]
        # A JSON string is a valid TOML basic string.
        lines += [f"{json.dumps(k)} = {json.dumps(v)}" for k, v in sorted(learned.items())]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text("\n".join(lines) + "\n", encoding="utf-8")
        temporary.replace(self.path)
