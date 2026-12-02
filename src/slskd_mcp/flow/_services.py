"""What Flow needs from outside: config, the clients, the Filer and a clock, built by server.py."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from slskd_mcp.config import Config
from slskd_mcp.domain import Clock, QueuedBatch, Release, SharedFile, TransferStatus, UserResponse
from slskd_mcp.filing import Filed, WeakMatch


class SlskdPort(Protocol):
    async def search(self, text: str) -> list[UserResponse]: ...
    async def list_folder(self, username: str, directory: str) -> list[SharedFile] | None: ...
    async def queue_batch(
        self, username: str, files: Sequence[SharedFile], *, destination: str, external_id: str
    ) -> QueuedBatch: ...
    async def batch_status(self, batch_id: str) -> list[TransferStatus] | None: ...


class MusicBrainzPort(Protocol):
    async def lookup_release(self, mbid: str) -> Release | None: ...


class FilerPort(Protocol):
    async def file(
        self, release: Release, folder: Path, *, top_genre: str, genres: Sequence[str]
    ) -> Filed | WeakMatch: ...


@dataclass(frozen=True)
class Services:
    config: Config
    slskd: SlskdPort
    musicbrainz: MusicBrainzPort
    filer: FilerPort
    clock: Clock
