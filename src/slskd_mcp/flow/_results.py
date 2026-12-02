"""What Flow returns. `server` turns these into tool output."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from slskd_mcp.domain import Candidate, Download, NearMiss, Release


@dataclass(frozen=True)
class RequestItem:
    mbid: str
    """A MusicBrainz Release ID, or a musicbrainz.org/release/… URL."""


@dataclass(frozen=True)
class CandidateChoice:
    choice_id: str
    candidate: Candidate
    recommended: bool


@dataclass(frozen=True)
class NeedsChoice:
    release: Release
    question: str
    choices: tuple[CandidateChoice, ...]
    status: Literal["needs_choice"] = "needs_choice"
    kind: Literal["candidate"] = "candidate"


@dataclass(frozen=True)
class Queued:
    download: Download
    status: Literal["queued"] = "queued"


@dataclass(frozen=True)
class Unavailable:
    release: Release
    near_miss: NearMiss | None
    searched: tuple[str, ...]
    status: Literal["unavailable"] = "unavailable"


@dataclass(frozen=True)
class NotFoundItem:
    input: str
    reason: str
    status: Literal["not_found"] = "not_found"


@dataclass(frozen=True)
class ItemError:
    input: str
    service: str
    message: str
    status: Literal["error"] = "error"


@dataclass(frozen=True)
class QueueFailed:
    reason: str
    status: Literal["queue_failed"] = "queue_failed"


ItemResult = NeedsChoice | Queued | QueueFailed | Unavailable | NotFoundItem | ItemError


@dataclass(frozen=True)
class ChoiceExpired:
    choice_id: str
    status: Literal["expired"] = "expired"


ChooseOutcome = Queued | ChoiceExpired | QueueFailed


@dataclass(frozen=True)
class FileFailure:
    filename: str
    reason: str


DownloadState = Literal["in_progress", "retrying", "filing_failed", "filed", "flagged", "failed"]
"""`retrying`: some files failed and only those were queued again from the same Candidate.
`filing_failed`: every file is in Staging but filing failed. It is tried again on the next
check, unless the undo left files in the Library."""

UNDERWAY: frozenset[DownloadState] = frozenset({"in_progress", "retrying"})
"""The states of a Download whose transfers are still running; every other state is settled."""

NoteKind = Literal["quality-mismatch", "path-collision", "staging-leftover"]
FlagKind = Literal["weak-match"]


@dataclass(frozen=True)
class FilingNote:
    """Something about a filed Download worth telling the user; not a Flag."""

    kind: NoteKind
    message: str
    paths: tuple[Path, ...]


@dataclass(frozen=True)
class DownloadReport:
    download: Download
    state: DownloadState
    percent: float
    speed: float
    """Bytes per second across the transfers moving now."""
    path: Path
    """The Download's folder in Staging, on the MCP host."""
    failures: tuple[FileFailure, ...] = ()
    library_paths: tuple[Path, ...] = ()
    """Where a `filed` Download's files now are."""
    notes: tuple[FilingNote, ...] = ()
    flag: FlagKind | None = None
    detail: str | None = None
    """Why it was flagged, or why filing failed."""
