"""The Filer: a stateless embedded beets runner, tagging one Release at a time into Ready."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import anyio.to_thread

from slskd_mcp.filing._beets import (
    file_release,
    generated_config,
    inspect_staged_sync,
    retag_genre,
)
from slskd_mcp.filing._results import Filed, StagedFolder, ToFile, WeakMatch


class Filer:
    def __init__(self, config: Mapping[str, Any]) -> None:
        self._config = config

    @classmethod
    def create(
        cls,
        *,
        ready: Path,
        passthrough: Mapping[str, Any] | None = None,
    ) -> Filer:
        """Build the private beets config targeting `ready`. Called on every config load."""
        config = generated_config(ready=ready, passthrough=passthrough or {})
        return cls(config)

    async def file(self, to_file: ToFile) -> Filed | WeakMatch:
        """Tag the staged folder as its Release and copy it into the Ready folder, then empty
        Staging.

        Runs embedded beets with a fresh ephemeral temporary DB for this run. A weak or partial
        match is skipped, leaving the files in Staging. An existing Ready-folder file is never
        overwritten: a clash gets beets' unique suffix and is reported.
        """
        return await anyio.to_thread.run_sync(lambda: file_release(self._config, to_file))

    async def inspect_staged(self, folder: Path) -> StagedFolder:
        """Read a staged folder once: its unanimous embedded `mb_albumid`, every readable
        audio file's duration, and whether audio remains."""
        return await anyio.to_thread.run_sync(inspect_staged_sync, folder)

    async def retag_genre(
        self,
        paths: Sequence[Path],
        genres: Sequence[str],
        *,
        track_genres: Mapping[str, Sequence[str]] | None = None,
    ) -> None:
        """Rewrite only the `genre` tag of files in place. Raises FilingFailed when a file
        can't be rewritten."""
        await anyio.to_thread.run_sync(
            lambda: retag_genre(paths, genres, track_genres=track_genres)
        )
