"""slskd HTTP API client (researched against 0.26.x; routes under /api/v0)."""

from __future__ import annotations

import base64
import uuid
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, cast
from urllib.parse import quote

import httpx
from pydantic import BaseModel, ConfigDict, Field

from slskd_mcp.clients.http import async_client
from slskd_mcp.domain import (
    Clock,
    EnqueueFailure,
    QueuedBatch,
    SharedFile,
    TransferPhase,
    TransferStatus,
    UploaderStatus,
    UserResponse,
)
from slskd_mcp.errors import AuthRejected, NotFound, ServiceUnavailable

SEARCH_POLL_INTERVAL = 1.0
SEARCH_MAX_WAIT = 90.0
"""slskd's own search timeout is an inactivity timeout, so a busy search can run long; stop it."""


class Access(StrEnum):
    READ_WRITE = "read_write"
    READ_ONLY = "read_only"


class Slskd:
    def __init__(self, http: httpx.AsyncClient, clock: Clock) -> None:
        self._http = http
        self._clock = clock

    @classmethod
    def create(
        cls,
        *,
        url: str,
        api_key: str,
        clock: Clock,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> Slskd:
        base = url.rstrip("/") + "/api/v0"
        return cls(async_client(base, headers={"X-API-Key": api_key}, transport=transport), clock)

    async def aclose(self) -> None:
        await self._http.aclose()

    # --- Search -----------------------------------------------------------------

    async def search(self, text: str) -> list[UserResponse]:
        """Start a search, wait for it to complete, and return each user's downloadable files."""
        search_id = str(uuid.uuid4())
        await self._request("POST", "/searches", json={"id": search_id, "searchText": text})
        waited = 0.0
        while True:
            state = _WireSearch.model_validate(
                (await self._request("GET", f"/searches/{search_id}")).json()
            )
            if state.is_complete:
                break
            if waited >= SEARCH_MAX_WAIT:
                # Stopping a search finalizes the responses gathered so far.
                await self._request("PUT", f"/searches/{search_id}")
                break
            await self._clock.sleep(SEARCH_POLL_INTERVAL)
            waited += SEARCH_POLL_INTERVAL
        raw = (await self._request("GET", f"/searches/{search_id}/responses")).json()
        return [_WireUserResponse.model_validate(r).to_domain() for r in cast(list[Any], raw)]

    async def list_folder(self, username: str, directory: str) -> list[SharedFile] | None:
        """Every file in one of a user's folders, or None when the user can't be reached."""
        response = await self._request(
            "POST",
            f"/users/{quote(username, safe='')}/directory",
            json={"directory": directory},
            allow={404, 500},
        )
        if response.is_error:
            return None
        body = response.json()
        directories = cast(list[Any], body if isinstance(body, list) else [body])
        files: list[SharedFile] = []
        for d in directories:
            wire = _WireDirectory.model_validate(d)
            name = wire.name or directory
            files.extend(f.to_domain(name) for f in wire.files)
        return files

    # --- Downloads --------------------------------------------------------------

    async def queue_batch(
        self,
        username: str,
        files: Sequence[SharedFile],
        *,
        destination: str,
        external_id: str,
    ) -> QueuedBatch:
        """Queue one user's files as one batch into `destination`, relative to slskd's downloads."""
        response = await self._request(
            "POST",
            "/transfers/downloads/batches",
            json={
                "id": str(uuid.uuid4()),
                "username": username,
                "files": [{"filename": f.filename, "size": f.size} for f in files],
                "options": {"destination": destination, "externalId": external_id},
            },
            allow={404},
        )
        if response.status_code == 404:
            raise NotFound(f"Soulseek user {username!r} is offline or unknown")
        wire = _WireBatchQueued.model_validate(response.json())
        return QueuedBatch(
            batch_id=wire.batch.id,
            failures=tuple(EnqueueFailure(f.filename, f.message) for f in wire.failures),
        )

    async def batch_status(self, batch_id: str) -> list[TransferStatus] | None:
        """Every transfer in a batch, or None when slskd no longer knows the batch."""
        response = await self._request(
            "GET", f"/transfers/downloads/batches/{batch_id}", allow={404}
        )
        if response.status_code == 404:
            return None
        return [t.to_domain() for t in _WireBatch.model_validate(response.json()).transfers]

    async def cancel(self, username: str, transfer_id: str) -> None:
        """Cancel one transfer. One slskd no longer knows is already gone, so a 404 is quiet.
        Whether slskd deletes the partial file itself is unverified (verify.md #7)."""
        await self._request(
            "DELETE",
            f"/transfers/downloads/{quote(username, safe='')}/{quote(transfer_id, safe='')}",
            allow={404},
        )

    # --- Health -----------------------------------------------------------------

    async def check_access(self) -> Access:
        """Whether the key is accepted, and whether it may search and download."""
        await self._request("GET", "/application/version")
        # Stopping a search needs ReadWrite; on an unknown id a permitted key just gets 404.
        probe = await self._request("PUT", f"/searches/{uuid.uuid4()}", allow={403, 404})
        return Access.READ_ONLY if probe.status_code == 403 else Access.READ_WRITE

    async def probe_file_visible(self, subdirectory: str, filename: str) -> bool:
        """Whether slskd's Files API lists `filename` in `subdirectory` of its downloads."""
        encoded = quote(base64.b64encode(subdirectory.encode()).decode(), safe="")
        response = await self._request(
            "GET", f"/files/downloads/directories/{encoded}", allow={404}
        )
        if response.status_code == 404:
            return False
        return filename in _file_names(response.json())

    async def downloads_directory(self) -> str | None:
        """The downloads directory slskd reports, or None if it can't be read."""
        try:
            response = await self._request("GET", "/files/downloads")
        except (ServiceUnavailable, AuthRejected):
            return None
        data = response.json()
        if isinstance(data, dict):
            full_name = cast(dict[str, Any], data).get("fullName")
            if isinstance(full_name, str) and full_name:
                return full_name
        return None

    # --- Plumbing ---------------------------------------------------------------

    async def _request(
        self, method: str, path: str, *, json: Any = None, allow: Iterable[int] = ()
    ) -> httpx.Response:
        try:
            response = await self._http.request(method, path, json=json)
        except httpx.HTTPError as e:
            raise ServiceUnavailable("slskd", f"can't reach slskd ({type(e).__name__})") from e
        if response.status_code == 401:
            raise AuthRejected("slskd", "401: API key not accepted")
        if response.status_code == 403 and 403 not in allow:
            raise AuthRejected("slskd", "403: the API key needs the ReadWrite role")
        if response.is_error and response.status_code not in allow:
            raise ServiceUnavailable("slskd", f"HTTP {response.status_code} from {method} {path}")
        return response


def _file_names(node: Any) -> set[str]:
    names: set[str] = set()
    if isinstance(node, dict):
        node = cast(dict[str, Any], node)
        for f in cast(list[Any], node.get("files") or []):
            if isinstance(f, dict):
                name = cast(dict[str, Any], f).get("name")
                if isinstance(name, str):
                    names.add(name)
        for d in cast(list[Any], node.get("directories") or []):
            names |= _file_names(d)
    return names


# --- Wire models: raw JSON stays inside this module ------------------------------


class _Wire(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)


class _WireSearch(_Wire):
    is_complete: bool = Field(alias="isComplete")


class _WireFile(_Wire):
    filename: str
    size: int
    extension: str = ""
    bit_rate: int | None = Field(default=None, alias="bitRate")
    bit_depth: int | None = Field(default=None, alias="bitDepth")
    sample_rate: int | None = Field(default=None, alias="sampleRate")
    length: int | None = None
    is_variable_bit_rate: bool | None = Field(default=None, alias="isVariableBitRate")

    def to_domain(self, directory: str | None = None) -> SharedFile:
        filename = self.filename
        if directory and "\\" not in filename:
            filename = f"{directory}\\{filename}"
        extension = self.extension or filename.rpartition(".")[2]
        return SharedFile(
            filename=filename,
            size=self.size,
            extension=extension.lower().lstrip("."),
            bit_rate=self.bit_rate,
            bit_depth=self.bit_depth,
            sample_rate=self.sample_rate,
            length_s=self.length,
            is_variable_bit_rate=self.is_variable_bit_rate,
        )


def _no_files() -> list[_WireFile]:
    return []


class _WireUserResponse(_Wire):
    username: str
    has_free_upload_slot: bool = Field(alias="hasFreeUploadSlot")
    queue_length: int = Field(alias="queueLength")
    upload_speed: int = Field(alias="uploadSpeed")
    files: list[_WireFile] = Field(default_factory=_no_files)

    def to_domain(self) -> UserResponse:
        return UserResponse(
            username=self.username,
            uploader_status=UploaderStatus(
                self.has_free_upload_slot, self.queue_length, self.upload_speed
            ),
            files=tuple(f.to_domain() for f in self.files),
        )


class _WireDirectory(_Wire):
    name: str = ""
    files: list[_WireFile] = Field(default_factory=_no_files)


class _WireFailure(_Wire):
    filename: str
    message: str = ""


class _WireBatchRef(_Wire):
    id: str


class _WireBatchQueued(_Wire):
    batch: _WireBatchRef
    failures: list[_WireFailure] = Field(default_factory=lambda: cast(list[_WireFailure], []))


class _WireTransfer(_Wire):
    filename: str
    size: int
    state: str
    bytes_transferred: int = Field(default=0, alias="bytesTransferred")
    average_speed: float = Field(default=0.0, alias="averageSpeed")
    exception: str | None = None
    id: str = ""
    started_at: datetime | None = Field(default=None, alias="startedAt")

    def to_domain(self) -> TransferStatus:
        phase = _phase(self.state)
        if phase is TransferPhase.REJECTED and _is_queue_full(self.exception):
            phase = TransferPhase.REJECTED_QUEUE_FULL
        return TransferStatus(
            filename=self.filename,
            size=self.size,
            phase=phase,
            bytes_transferred=self.bytes_transferred,
            average_speed=self.average_speed,
            exception=self.exception,
            transfer_id=self.id,
            started_at=_utc(self.started_at),
        )


def _utc(at: datetime | None) -> datetime | None:
    """slskd writes `startedAt` with a `Z` but some other times without one; all are UTC."""
    if at is None or at.tzinfo is not None:
        return at
    return at.replace(tzinfo=UTC)


_QUEUE_FULL_REASONS = ("too many files", "too many megabytes", "queue full", "queue is full")
"""Rejection reasons Soulseek clients give when the uploader's queue limit is reached.

slskd reports them as `"Transfer rejected: Too many files"` (recorded from 0.26.2,
verify.md #6), so they are matched anywhere in the text. "Too many files" and "Too many
megabytes" are what slskd and Nicotine+ send; "Queue full" and "Queue is full" are kept
for other clients and have not been seen.

slskd also sends "Too many files this week", "Too many megabytes today" and the like for
its weekly and daily per-user limits (`Application.cs`). A retry won't get past those in
the same run, so a reason ending in one of `_LIMIT_PERIODS` is not queue-full."""

_LIMIT_PERIODS = ("this week", "today")


def _is_queue_full(exception: str | None) -> bool:
    text = (exception or "").lower().strip().rstrip(".")
    if text.endswith(_LIMIT_PERIODS):
        return False
    return any(reason in text for reason in _QUEUE_FULL_REASONS)


_FINAL = {
    "Succeeded": TransferPhase.SUCCEEDED,
    "Cancelled": TransferPhase.CANCELLED,
    "TimedOut": TransferPhase.TIMED_OUT,
    "Errored": TransferPhase.ERRORED,
    "Rejected": TransferPhase.REJECTED,
    "Aborted": TransferPhase.ABORTED,
}
_UNDERWAY = {
    "InProgress": TransferPhase.IN_PROGRESS,
    "Initializing": TransferPhase.INITIALIZING,
    "Requested": TransferPhase.REQUESTED,
}


def _phase(state: str) -> TransferPhase:
    """slskd serializes its TransferStates flags enum as `"Completed, Succeeded"` and so on."""
    flags = {part.strip() for part in state.split(",")}
    if "Completed" in flags:
        reasons = [_FINAL[f] for f in flags if f in _FINAL]
        # A final state we don't know is still final; never leave a Download waiting on it,
        # and never retry it.
        return reasons[0] if reasons else TransferPhase.UNKNOWN_FAILURE
    for flag, phase in _UNDERWAY.items():
        if flag in flags:
            return phase
    if "Queued" in flags:
        if "Locally" in flags:
            return TransferPhase.QUEUED_LOCALLY
        if "Remotely" in flags:
            return TransferPhase.QUEUED_REMOTELY
    return TransferPhase.QUEUED


class _WireBatch(_Wire):
    transfers: list[_WireTransfer] = Field(default_factory=lambda: cast(list[_WireTransfer], []))
