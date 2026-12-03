from __future__ import annotations

import base64
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import unquote

import httpx
import pytest

from slskd_mcp.clients.slskd import Access, Slskd
from slskd_mcp.domain import SharedFile, TransferPhase, UploaderStatus
from slskd_mcp.errors import AuthRejected, NotFound, ServiceUnavailable
from tests.fakes.clock import FakeClock
from tests.fixtures.load import fixture

pytestmark = pytest.mark.anyio

FLAC_FOLDER = "@@user1\\Music\\Radiohead\\1997 - OK Computer [FLAC]"
BATCH = "9a1d7c55-0e5b-4a8e-8a8e-7f1c2b3d4e5f"

Route = Callable[[httpx.Request], httpx.Response]


class Server:
    """Routes "METHOD /path" to a queue of (status, body) replies and records requests."""

    def __init__(self, routes: dict[str, list[tuple[int, Any]]]) -> None:
        self.routes = routes
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = unquote(request.url.raw_path.decode().split("?")[0])
        for key, replies in self.routes.items():
            method, _, pattern = key.partition(" ")
            if method == request.method and _matches(pattern, path):
                status, body = replies.pop(0) if len(replies) > 1 else replies[0]
                return httpx.Response(status, json=body)
        return httpx.Response(404, json={"error": f"no route {request.method} {path}"})


def _matches(pattern: str, path: str) -> bool:
    p, q = pattern.split("/"), path.split("/")
    return len(p) == len(q) and all(a in ("*", b) for a, b in zip(p, q, strict=True))


def slskd(server: Server, clock: FakeClock | None = None) -> Slskd:
    return Slskd.create(
        url="http://slskd.lan:5030",
        api_key="secret-key",
        clock=clock or FakeClock(),
        transport=httpx.MockTransport(server),
    )


async def test_search_polls_until_complete_then_returns_each_users_files():
    server = Server(
        {
            "POST /api/v0/searches": [(200, fixture("slskd", "search-started"))],
            "GET /api/v0/searches/*": [
                (200, fixture("slskd", "search-in-progress")),
                (200, fixture("slskd", "search-complete")),
            ],
            "GET /api/v0/searches/*/responses": [
                (200, fixture("slskd", "search-responses-ok-computer"))
            ],
        }
    )

    responses = await slskd(server).search("Radiohead OK Computer")

    started = json.loads(server.requests[0].content)
    assert started["searchText"] == "Radiohead OK Computer"
    assert server.requests[0].headers["x-api-key"] == "secret-key"
    flacfan, mp3fan = responses
    assert flacfan.username == "flacfan"
    assert flacfan.uploader_status.has_free_upload_slot
    assert flacfan.uploader_status.upload_speed == 2400000
    assert len(flacfan.files) == 4
    airbag = flacfan.files[0]
    assert airbag == SharedFile(
        filename=f"{FLAC_FOLDER}\\01 - Airbag.flac",
        size=30000000,
        extension="flac",
        bit_depth=16,
        sample_rate=44100,
        length_s=284,
    )
    assert mp3fan.uploader_status == UploaderStatus(False, 3, 800000)
    assert len(mp3fan.files) == 3, "locked files can't be downloaded"
    assert mp3fan.files[0].bit_rate == 320


async def test_search_that_never_completes_is_stopped_and_read():
    clock = FakeClock()
    server = Server(
        {
            "POST /api/v0/searches": [(200, fixture("slskd", "search-started"))],
            "GET /api/v0/searches/*": [(200, fixture("slskd", "search-in-progress"))],
            "PUT /api/v0/searches/*": [(200, fixture("slskd", "search-complete"))],
            "GET /api/v0/searches/*/responses": [(200, [])],
        }
    )

    assert await slskd(server, clock).search("x") == []
    assert any(r.method == "PUT" for r in server.requests)


async def test_list_folder_returns_full_remote_paths():
    server = Server({"POST /api/v0/users/*/directory": [(200, fixture("slskd", "directory-flac"))]})

    files = await slskd(server).list_folder("flacfan", FLAC_FOLDER)

    assert files is not None
    assert [f.basename for f in files] == [
        "01 - Airbag.flac",
        "02 - Paranoid Android.flac",
        "03 - Subterranean Homesick Alien.flac",
        "folder.jpg",
        "OK Computer.cue",
    ]
    assert all(f.directory == FLAC_FOLDER for f in files)
    assert files[1].length_s == 383
    assert json.loads(server.requests[0].content) == {"directory": FLAC_FOLDER}


async def test_list_folder_of_an_offline_user_is_none():
    server = Server({"POST /api/v0/users/*/directory": [(404, {})]})

    assert await slskd(server).list_folder("gone", FLAC_FOLDER) is None


async def test_queue_batch_sends_files_destination_and_external_id():
    server = Server(
        {"POST /api/v0/transfers/downloads/batches": [(201, fixture("slskd", "batch-queued"))]}
    )
    files = [SharedFile(f"{FLAC_FOLDER}\\01 - Airbag.flac", 30000000, "flac")]

    queued = await slskd(server).queue_batch(
        "flacfan", files, destination="slskd-mcp/OK Computer", external_id="mbid-1"
    )

    assert queued.batch_id == BATCH
    assert queued.failures == ()
    body = json.loads(server.requests[0].content)
    assert body["username"] == "flacfan"
    assert body["files"] == [{"filename": f"{FLAC_FOLDER}\\01 - Airbag.flac", "size": 30000000}]
    assert body["options"] == {"destination": "slskd-mcp/OK Computer", "externalId": "mbid-1"}


async def test_queue_batch_reports_files_that_failed_to_enqueue():
    server = Server(
        {
            "POST /api/v0/transfers/downloads/batches": [
                (207, fixture("slskd", "batch-queued-partial-failure"))
            ]
        }
    )

    queued = await slskd(server).queue_batch("flacfan", [], destination="d", external_id="m")

    [failure] = queued.failures
    assert failure.filename.endswith("03 - Subterranean Homesick Alien.flac")
    assert "already queued" in failure.message


async def test_queue_batch_to_an_offline_user_is_not_found():
    server = Server({"POST /api/v0/transfers/downloads/batches": [(404, {})]})

    with pytest.raises(NotFound):
        await slskd(server).queue_batch("gone", [], destination="d", external_id="m")


async def test_batch_status_returns_each_transfer():
    server = Server(
        {
            "GET /api/v0/transfers/downloads/batches/*": [
                (200, fixture("slskd", "batch-status-in-progress"))
            ]
        }
    )

    transfers = await slskd(server).batch_status(BATCH)

    assert transfers is not None
    assert [t.phase for t in transfers] == [
        TransferPhase.SUCCEEDED,
        TransferPhase.IN_PROGRESS,
        TransferPhase.QUEUED_REMOTELY,
    ]
    assert [t.is_completed for t in transfers] == [True, False, False]
    assert transfers[1].bytes_transferred == 15000000
    assert transfers[1].average_speed == 1200000.0


async def test_each_transfer_carries_its_id_and_when_it_started():
    server = Server(
        {
            "GET /api/v0/transfers/downloads/batches/*": [
                (200, fixture("slskd", "batch-status-in-progress"))
            ]
        }
    )

    transfers = await slskd(server).batch_status(BATCH) or []

    assert [t.transfer_id for t in transfers] == [
        "00000000-0000-0000-0000-000000000001",
        "00000000-0000-0000-0000-000000000002",
        "00000000-0000-0000-0000-000000000003",
    ]
    assert transfers[1].started_at == datetime(2026, 12, 1, 12, 1, 5, tzinfo=UTC)
    assert transfers[2].started_at is None
    assert [t.has_started for t in transfers] == [True, True, False]


async def test_recorded_start_times_are_utc():
    server = Server(
        {
            "GET /api/v0/transfers/downloads/batches/*": [
                (200, fixture("slskd", "recorded-batch-status-succeeded"))
            ]
        }
    )

    first, *_ = await slskd(server).batch_status(BATCH) or []

    assert first.started_at is not None
    assert first.started_at.tzinfo is not None
    assert first.started_at.utcoffset() == timedelta(0)


async def test_cancel_sends_delete_for_the_users_transfer():
    server = Server({"DELETE /api/v0/transfers/downloads/*/*": [(204, None)]})

    await slskd(server).cancel("flac fan", "00000000-0000-0000-0000-000000000002")

    [request] = server.requests
    assert request.method == "DELETE"
    assert request.url.raw_path.decode().split("?")[0] == (
        "/api/v0/transfers/downloads/flac%20fan/00000000-0000-0000-0000-000000000002"
    )


async def test_cancelling_a_transfer_slskd_no_longer_knows_is_quiet():
    server = Server({})

    await slskd(server).cancel("flacfan", "00000000-0000-0000-0000-000000000009")


async def test_errored_transfers_carry_their_reason():
    server = Server(
        {
            "GET /api/v0/transfers/downloads/batches/*": [
                (200, fixture("slskd", "batch-status-errored"))
            ]
        }
    )

    transfers = await slskd(server).batch_status(BATCH)

    assert transfers is not None
    assert all(t.is_completed for t in transfers)
    assert [t.is_succeeded for t in transfers] == [True, False, False]
    assert [t.phase for t in transfers] == [
        TransferPhase.SUCCEEDED,
        TransferPhase.ERRORED,
        TransferPhase.REJECTED,
    ]
    assert transfers[2].exception == "Transfer rejected: File not shared."


@pytest.mark.parametrize(
    ("basename", "phase"),
    [
        ("01 - Airbag.flac", TransferPhase.ERRORED),
        ("02 - Paranoid Android.flac", TransferPhase.TIMED_OUT),
        ("03 - Subterranean Homesick Alien.flac", TransferPhase.REJECTED_QUEUE_FULL),
        ("04 - Exit Music (For a Film).flac", TransferPhase.REJECTED_QUEUE_FULL),
        ("05 - Let Down.flac", TransferPhase.REJECTED_QUEUE_FULL),
        ("06 - Karma Police.flac", TransferPhase.REJECTED),
        ("07 - Fitter Happier.flac", TransferPhase.REJECTED),
        ("08 - Electioneering.flac", TransferPhase.ABORTED),
        ("09 - Climbing Up the Walls.flac", TransferPhase.CANCELLED),
        ("10 - No Surprises.flac", TransferPhase.UNKNOWN_FAILURE),
        # slskd's weekly and daily per-user limits: a retry won't get past them.
        ("11 - Lucky.flac", TransferPhase.REJECTED),
        ("12 - The Tourist.flac", TransferPhase.REJECTED),
        ("13 - Polyethylene (Parts 1 & 2).flac", TransferPhase.REJECTED),
        ("14 - Pearly.flac", TransferPhase.REJECTED),
    ],
)
async def test_a_rejection_for_a_full_queue_is_told_apart(basename: str, phase: TransferPhase):
    server = Server(
        {
            "GET /api/v0/transfers/downloads/batches/*": [
                (200, fixture("slskd", "batch-status-every-failure"))
            ]
        }
    )

    transfers = await slskd(server).batch_status(BATCH) or []

    [transfer] = [t for t in transfers if t.filename.endswith("\\" + basename)]
    assert transfer.phase is phase


async def test_a_rejected_key_is_auth_rejected():
    server = Server({"POST /api/v0/searches": [(401, {})]})

    with pytest.raises(AuthRejected):
        await slskd(server).search("x")


async def test_an_unreachable_slskd_is_service_unavailable():
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    client = Slskd.create(
        url="http://slskd.lan:5030",
        api_key="k",
        clock=FakeClock(),
        transport=httpx.MockTransport(refuse),
    )

    with pytest.raises(ServiceUnavailable) as raised:
        await client.search("x")
    assert raised.value.service == "slskd"


@pytest.mark.parametrize(("status", "access"), [(404, Access.READ_WRITE), (403, Access.READ_ONLY)])
async def test_check_access_tells_a_read_only_key_apart(status: int, access: Access):
    server = Server(
        {
            "GET /api/v0/application/version": [(200, fixture("slskd", "application-version"))],
            "PUT /api/v0/searches/*": [(status, {})],
        }
    )

    assert await slskd(server).check_access() is access


async def test_check_access_with_a_rejected_key_raises():
    server = Server({"GET /api/v0/application/version": [(401, {})]})

    with pytest.raises(AuthRejected):
        await slskd(server).check_access()


async def test_probe_file_visible_looks_in_the_staging_folder_through_the_files_api():
    server = Server(
        {
            "GET /api/v0/files/downloads/directories/*": [
                (200, fixture("slskd", "files-staging-with-probe"))
            ]
        }
    )
    client = slskd(server)

    assert await client.probe_file_visible("slskd-mcp", ".slskd-mcp-probe-abc123")
    assert not await client.probe_file_visible("slskd-mcp", ".slskd-mcp-probe-other")
    encoded = unquote(server.requests[0].url.raw_path.decode().rsplit("/", 1)[1])
    assert base64.b64decode(encoded).decode() == "slskd-mcp"


async def test_probe_of_a_missing_folder_is_not_visible():
    server = Server({"GET /api/v0/files/downloads/directories/*": [(404, {})]})

    assert not await slskd(server).probe_file_visible("slskd-mcp", ".probe")


@pytest.mark.parametrize(
    ("state", "phase"),
    [
        ("Requested", TransferPhase.REQUESTED),
        ("Queued", TransferPhase.QUEUED),
        ("Queued, Locally", TransferPhase.QUEUED_LOCALLY),
        ("Queued, Remotely", TransferPhase.QUEUED_REMOTELY),
        ("Initializing", TransferPhase.INITIALIZING),
        ("InProgress", TransferPhase.IN_PROGRESS),
        ("Completed, Succeeded", TransferPhase.SUCCEEDED),
        ("Completed, Cancelled", TransferPhase.CANCELLED),
        ("Completed, TimedOut", TransferPhase.TIMED_OUT),
        ("Completed, Errored", TransferPhase.ERRORED),
        ("Completed, Rejected", TransferPhase.REJECTED),
        ("Completed, Aborted", TransferPhase.ABORTED),
        ("Succeeded, Completed", TransferPhase.SUCCEEDED),
        ("Completed, SomethingNew", TransferPhase.UNKNOWN_FAILURE),
        ("SomethingNew", TransferPhase.QUEUED),
    ],
)
async def test_slskd_state_flags_become_a_phase(state: str, phase: TransferPhase):
    body = fixture("slskd", "batch-status-in-progress")
    body["transfers"] = body["transfers"][:1]
    body["transfers"][0]["state"] = state
    server = Server({"GET /api/v0/transfers/downloads/batches/*": [(200, body)]})

    [transfer] = await slskd(server).batch_status(BATCH) or []

    assert transfer.phase is phase


# --- Recorded from slskd 0.26.2 (verify.md #4, #5); usernames and share roots scrubbed ---

JNANA_CD1 = (
    "@@share\\Music\\Genshin Impact - Forest of Jnana and Vidya "
    "(Original Game Soundtrack) (2022)\\CD1"
)


async def test_recorded_search_that_timed_out_counts_as_complete():
    server = Server(
        {
            "POST /api/v0/searches": [(200, fixture("slskd", "search-started"))],
            "GET /api/v0/searches/*": [(200, fixture("slskd", "recorded-search-complete"))],
            "GET /api/v0/searches/*/responses": [
                (200, fixture("slskd", "recorded-search-responses"))
            ],
        }
    )

    responses = await slskd(server).search("HOYO MiX Forest of Jnana and Vidya")

    assert not any(r.method == "PUT" for r in server.requests), "TimedOut is final"
    assert [r.username for r in responses] == [f"uploader-{n}" for n in range(1, 7)]
    first = responses[0]
    assert first.uploader_status == UploaderStatus(True, 0, 8260660)
    assert len(first.files) == 100
    assert first.files[0] == SharedFile(
        filename=f"{JNANA_CD1}\\001 - Sumeru.flac",
        size=25577853,
        extension="flac",
        bit_depth=16,
        sample_rate=44100,
        length_s=285,
    )


async def test_recorded_folder_listing_is_a_list_of_folders():
    server = Server(
        {"POST /api/v0/users/*/directory": [(200, fixture("slskd", "recorded-directory"))]}
    )

    files = await slskd(server).list_folder("uploader-1", JNANA_CD1)

    assert files is not None
    assert len(files) == 34
    assert all(f.directory == JNANA_CD1 for f in files)
    assert files[0].basename == "001 - Sumeru.flac"


async def test_recorded_succeeded_batch_has_every_transfer_succeeded():
    server = Server(
        {
            "GET /api/v0/transfers/downloads/batches/*": [
                (200, fixture("slskd", "recorded-batch-status-succeeded"))
            ]
        }
    )

    transfers = await slskd(server).batch_status(BATCH) or []

    assert len(transfers) == 100
    assert all(t.phase is TransferPhase.SUCCEEDED for t in transfers)
    assert all(t.bytes_transferred == t.size for t in transfers)


async def test_recorded_staging_listing_without_the_probe_is_not_visible():
    """Subfolders come back without their files; a folder name is never taken for the probe."""
    server = Server(
        {
            "GET /api/v0/files/downloads/directories/*": [
                (200, fixture("slskd", "recorded-files-staging"))
            ]
        }
    )

    assert not await slskd(server).probe_file_visible(
        "slskd-mcp",
        # MusicBrainz spells the artist with U+2010 HYPHEN.
        "HOYO\u2010MiX - Genshin Impact_ Forest of Jnana and Vidya "
        "(Original Game Soundtrack) (2022)",
    )


# --- Recorded from slskd 0.26.2 (verify.md #6); usernames, share roots and IPs scrubbed ---


def _recorded_failures_as_a_batch() -> dict[str, Any]:
    """Past failed downloads, read from `GET /transfers/downloads?includeRemoved=true`.

    None of them belonged to a batch, so they are served as one: slskd returns the same
    transfer record from both endpoints.
    """
    users = fixture("slskd", "recorded-downloads-failed")
    return {
        "transfers": [f for u in users for d in u["directories"] for f in d["files"]],
    }


@pytest.mark.parametrize(
    ("exception", "phase"),
    [
        ("Transfer failed: Read error: Remote connection closed", TransferPhase.ERRORED),
        (
            "Failed to establish a direct or indirect transfer connection to "
            "uploader-2 (192.0.2.1:50300)",
            TransferPhase.ERRORED,
        ),
        ("Download reported as failed by remote client", TransferPhase.ERRORED),
        ("Application shut down", TransferPhase.ERRORED),
        ("The wait timed out after 15000 milliseconds", TransferPhase.TIMED_OUT),
        ("Transfer rejected: Too many files", TransferPhase.REJECTED_QUEUE_FULL),
        ("Transfer rejected: File not shared.", TransferPhase.REJECTED),
        ("Transfer rejected: File not found.", TransferPhase.REJECTED),
        (
            "Transfer aborted: the remote size of 45616109 does not match expected size 45611612",
            TransferPhase.ABORTED,
        ),
        ("A task was canceled.", TransferPhase.CANCELLED),
    ],
)
async def test_recorded_failure_becomes_its_phase(exception: str, phase: TransferPhase):
    server = Server(
        {"GET /api/v0/transfers/downloads/batches/*": [(200, _recorded_failures_as_a_batch())]}
    )

    transfers = await slskd(server).batch_status(BATCH) or []

    [transfer] = [t for t in transfers if t.exception == exception]
    assert transfer.phase is phase
    assert transfer.is_completed


async def test_recorded_inactivity_timeout_can_end_errored_or_timed_out():
    """The same reason text ends either state, so the state, not the text, decides."""
    server = Server(
        {"GET /api/v0/transfers/downloads/batches/*": [(200, _recorded_failures_as_a_batch())]}
    )

    transfers = await slskd(server).batch_status(BATCH) or []

    timeouts = [t for t in transfers if (t.exception or "").startswith("Inactivity timeout")]
    assert {t.phase for t in timeouts} == {TransferPhase.TIMED_OUT, TransferPhase.ERRORED}
    assert all(t.is_retryable for t in timeouts)


async def test_recorded_re_enqueued_file_starts_again_as_requested():
    """Re-posting a finished file makes a new transfer in a new batch, not yet final."""
    server = Server(
        {
            "GET /api/v0/transfers/downloads/batches/*": [
                (200, fixture("slskd", "recorded-batch-status-retry-requested"))
            ]
        }
    )

    [transfer] = await slskd(server).batch_status(BATCH) or []

    assert transfer.phase is TransferPhase.REQUESTED
    assert not transfer.is_completed


async def test_recorded_rejected_batch_carries_slskds_reason():
    server = Server(
        {
            "GET /api/v0/transfers/downloads/batches/*": [
                (200, fixture("slskd", "recorded-batch-status-rejected"))
            ]
        }
    )

    [transfer] = await slskd(server).batch_status(BATCH) or []

    assert transfer.phase is TransferPhase.REJECTED
    assert transfer.exception == "Transfer rejected: File not shared."
    assert not transfer.is_retryable


async def test_a_succeeded_transfer_keeps_the_exception_from_a_failed_move():
    """slskd 0.26.2 marks a transfer Succeeded even when moving it into the destination fails,
    and leaves the move's error in `exception` (32 such transfers in a real history)."""
    server = Server(
        {
            "GET /api/v0/transfers/downloads/batches/*": [
                (200, fixture("slskd", "batch-status-succeeded-access-denied"))
            ]
        }
    )

    _, unmoved = await slskd(server).batch_status(BATCH) or []

    assert unmoved.is_succeeded
    assert unmoved.exception is not None
    assert unmoved.exception.startswith("Access to the path ")
    assert unmoved.exception.endswith(" is denied.")
