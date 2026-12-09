"""In-memory slskd: users share folders, searches match words, batches move on command."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

import anyio

from slskd_mcp.clients.slskd import Access
from slskd_mcp.domain import (
    EnqueueFailure,
    QueuedBatch,
    SharedFile,
    TransferPhase,
    TransferStatus,
    UploaderStatus,
    UserResponse,
)
from slskd_mcp.errors import NotFound, SlskdMcpError
from tests.fakes.clock import FakeClock


@dataclass
class _User:
    free: bool = True
    queue: int = 0
    speed: int = 1_000_000
    files: list[SharedFile] = field(default_factory=lambda: [])
    online: bool = True


@dataclass
class QueuedCall:
    username: str
    files: list[SharedFile]
    destination: str
    external_id: str


ACCESS_DENIED = (
    "Access to the path '/downloads/slskd-mcp/Radiohead - OK Computer (1997)/"
    "02 - Paranoid Android.flac' is denied."
)
"""The `exception` slskd 0.26.2 leaves on a Succeeded transfer it could not move into the
destination (recorded in `fixtures/slskd/batch-status-succeeded-access-denied.json`)."""


class FakeSlskd:
    def __init__(self, downloads_dir: Path, clock: FakeClock) -> None:
        self.downloads_dir = downloads_dir
        self.clock = clock
        self.users: dict[str, _User] = {}
        self.searches: list[str] = []
        self.queued: dict[str, QueuedCall] = {}
        self.transfers: dict[str, list[TransferStatus]] = {}
        self.enqueue_fails: set[str] = set()
        self._scheduled: list[tuple[float, str]] = []
        self.access: Access | SlskdMcpError = Access.READ_WRITE
        self.sees_downloads_dir: Path = downloads_dir
        """The folder slskd really downloads into; differs from `downloads_dir` on a bad mount."""
        self.probed: list[tuple[str, str]] = []
        self.cancelled: list[tuple[str, str]] = []
        """(username, transfer ID) of each transfer cancelled."""
        self._hold: anyio.Event | None = None

    # --- Scenario setup -------------------------------------------------------------

    def share(
        self,
        username: str,
        files: Sequence[SharedFile],
        *,
        free: bool = True,
        queue: int = 0,
        speed: int = 1_000_000,
    ) -> None:
        user = self.users.setdefault(username, _User(free, queue, speed))
        user.files.extend(files)

    def go_offline(self, username: str) -> None:
        self.users[username].online = False

    def hold_queueing(self) -> anyio.Event:
        """Queueing a batch waits, as a slow slskd would, until the returned event is set."""
        self._hold = anyio.Event()
        return self._hold

    def fail_enqueue(self, basename: str) -> None:
        self.enqueue_fails.add(basename)

    def progress(
        self, batch_id: str, basename: str, phase: TransferPhase, done: int, speed: float = 0
    ) -> None:
        """The transfer moves to `phase` with `done` bytes; once bytes move or it is in
        progress, it has started, at the clock's time."""
        moving = done > 0 or phase is TransferPhase.IN_PROGRESS
        self.transfers[batch_id] = [
            replace(
                t,
                phase=phase,
                bytes_transferred=done,
                average_speed=speed,
                started_at=t.started_at or (self.clock.now() if moving else None),
            )
            if t.filename.endswith("\\" + basename)
            else t
            for t in self.transfers[batch_id]
        ]

    def complete(self, batch_id: str, *, write_files: bool = True) -> None:
        """Every transfer succeeds; slskd moves the files into the destination."""
        call = self.queued[batch_id]
        for t in self.transfers[batch_id]:
            self.progress(batch_id, t.filename.rpartition("\\")[2], TransferPhase.SUCCEEDED, t.size)
            if write_files:
                folder = self.downloads_dir / call.destination
                folder.mkdir(parents=True, exist_ok=True)
                target = folder / t.filename.rpartition("\\")[2]
                n = 0
                while target.exists():  # slskd renames on a clash by appending a number
                    n += 1
                    stem, _, ext = t.filename.rpartition("\\")[2].rpartition(".")
                    target = folder / f"{stem}_{n}.{ext}"
                target.write_bytes(b"audio")

    def complete_at(self, batch_id: str, monotonic: float) -> None:
        self._scheduled.append((monotonic, batch_id))

    def fail(self, batch_id: str, basename: str, phase: TransferPhase, exception: str) -> None:
        """The transfer ends in `phase`; slskd never moves a failed file into the destination."""
        self.progress(batch_id, basename, phase, 0)
        self._leave_unmoved(batch_id, basename, exception)

    def succeed_unmoved(self, batch_id: str, basename: str, exception: str) -> None:
        """The transfer stays Succeeded, but slskd could not move the file into the
        destination, as slskd 0.26.2 does on a permissions error."""
        self._leave_unmoved(batch_id, basename, exception)

    def _leave_unmoved(self, batch_id: str, basename: str, exception: str) -> None:
        """The transfer carries `exception`, and its file is not in the destination."""
        self.transfers[batch_id] = [
            replace(t, exception=exception) if t.filename.endswith("\\" + basename) else t
            for t in self.transfers[batch_id]
        ]
        (self.downloads_dir / self.queued[batch_id].destination / basename).unlink(missing_ok=True)

    # --- The Slskd interface ----------------------------------------------------

    async def check_access(self) -> Access:
        if isinstance(self.access, SlskdMcpError):
            raise self.access
        return self.access

    async def probe_file_visible(self, subdirectory: str, filename: str) -> bool:
        self.probed.append((subdirectory, filename))
        return (self.sees_downloads_dir / subdirectory / filename).is_file()

    async def downloads_directory(self) -> str | None:
        return str(self.sees_downloads_dir)

    async def search(self, text: str) -> list[UserResponse]:
        self.searches.append(text)
        words = [w.lower() for w in text.split()]
        responses: list[UserResponse] = []
        for name, user in self.users.items():
            if not user.online:
                continue
            matching = [f for f in user.files if all(w in f.filename.lower() for w in words)]
            if matching:
                responses.append(
                    UserResponse(
                        name,
                        UploaderStatus(user.free, user.queue, user.speed),
                        tuple(matching),
                    )
                )
        return responses

    async def list_folder(self, username: str, directory: str) -> list[SharedFile] | None:
        user = self.users.get(username)
        if user is None or not user.online:
            return None
        return [f for f in user.files if f.directory == directory]

    async def queue_batch(
        self,
        username: str,
        files: Sequence[SharedFile],
        *,
        destination: str,
        external_id: str,
    ) -> QueuedBatch:
        if self._hold:
            await self._hold.wait()
        user = self.users.get(username)
        if user is None or not user.online:
            raise NotFound(f"Soulseek user {username!r} is offline or unknown")
        batch_id = f"batch-{len(self.queued) + 1}"
        self.queued[batch_id] = QueuedCall(username, list(files), destination, external_id)
        failures = [
            EnqueueFailure(f.filename, "already queued")
            for f in files
            if f.basename in self.enqueue_fails
        ]
        failed = {f.filename for f in failures}
        self.transfers[batch_id] = [
            TransferStatus(
                f.filename,
                f.size,
                TransferPhase.QUEUED_REMOTELY,
                0,
                0.0,
                None,
                transfer_id=f"{batch_id}/{i}",
            )
            for i, f in enumerate(files)
            if f.filename not in failed
        ]
        return QueuedBatch(batch_id, tuple(failures))

    def register_batch(
        self,
        batch_id: str,
        username: str,
        files: Sequence[SharedFile],
        *,
        destination: str,
        external_id: str = "",
    ) -> None:
        """A batch already queued by an earlier process: what `queue_batch` leaves behind."""
        self.queued[batch_id] = QueuedCall(username, list(files), destination, external_id)
        self.transfers[batch_id] = [
            TransferStatus(
                f.filename,
                f.size,
                TransferPhase.QUEUED_REMOTELY,
                0,
                0.0,
                None,
                transfer_id=f"{batch_id}/{i}",
            )
            for i, f in enumerate(files)
        ]

    async def cancel(self, username: str, transfer_id: str) -> None:
        self.cancelled.append((username, transfer_id))
        for batch_id, transfers in self.transfers.items():
            self.transfers[batch_id] = [
                replace(t, phase=TransferPhase.CANCELLED, average_speed=0.0)
                if t.transfer_id == transfer_id and not t.is_completed
                else t
                for t in transfers
            ]

    async def batch_status(self, batch_id: str) -> list[TransferStatus] | None:
        for at, scheduled in list(self._scheduled):
            if scheduled == batch_id and self.clock.monotonic() >= at:
                self._scheduled.remove((at, scheduled))
                self.complete(batch_id)
        return self.transfers.get(batch_id)


def folder_of(
    *names_and_lengths: tuple[str, int], folder: str, depth: int = 16
) -> list[SharedFile]:
    """FLAC files `NN - <name>.flac` in `folder`."""
    return [
        SharedFile(
            filename=f"{folder}\\{i + 1:02d} - {re.sub(r'[^\w ]', '', name)}.flac",
            size=30_000_000,
            extension="flac",
            bit_depth=depth,
            sample_rate=44100,
            length_s=length,
        )
        for i, (name, length) in enumerate(names_and_lengths)
    ]
