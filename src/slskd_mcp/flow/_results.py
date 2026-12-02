"""What Flow returns. `server` turns these into tool output."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from slskd_mcp.domain import (
    Candidate,
    Download,
    NearMiss,
    Release,
    ReleaseGroupSummary,
    SearchTerms,
    Track,
)


@dataclass(frozen=True)
class RequestItem:
    """One wanted Release or Track: by `mbid`, by fields, or by free-text `query`."""

    mbid: str | None = None
    """A MusicBrainz Release ID, or a musicbrainz.org/release/… URL."""
    artist: str | None = None
    release: str | None = None
    track: str | None = None
    """Set for a single Track."""
    query: str | None = None
    """Free text the model couldn't split into fields; goes to MusicBrainz search as is."""

    @property
    def terms(self) -> SearchTerms:
        return SearchTerms(self.artist, self.release, self.track, self.query)

    def describe(self) -> str:
        """The item as the user would recognise it, for results that have no Release."""
        if self.mbid:
            return self.mbid
        named = [
            f"{label}: {value}"
            for label, value in (
                ("artist", self.artist),
                ("release", self.release),
                ("track", self.track),
                ("query", self.query),
            )
            if value
        ]
        return ", ".join(named) or "(empty item)"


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
    track: Track | None = None
    """Set for a single Track: only its file is downloaded from the chosen folder."""
    status: Literal["needs_choice"] = "needs_choice"
    kind: Literal["candidate"] = "candidate"


@dataclass(frozen=True)
class ReleaseGroupChoice:
    choice_id: str
    release_group: ReleaseGroupSummary


@dataclass(frozen=True)
class NeedsReleaseGroupChoice:
    """More than one Release group fits a request by fields or free text equally well."""

    input: str
    question: str
    choices: tuple[ReleaseGroupChoice, ...]
    status: Literal["needs_choice"] = "needs_choice"
    kind: Literal["release_group"] = "release_group"


@dataclass(frozen=True)
class Flagged:
    """MusicBrainz has no such Release, even after the looser searches. Nothing downloads.

    Interim: reported, not saved, until Flags are kept in state.db."""

    input: str
    reason: str
    hint: str
    flag: Literal["missing-release"] = "missing-release"
    status: Literal["flagged"] = "flagged"


@dataclass(frozen=True)
class Queued:
    download: Download
    status: Literal["queued"] = "queued"


@dataclass(frozen=True)
class Unavailable:
    release: Release
    near_miss: NearMiss | None
    searched: tuple[str, ...]
    track: Track | None = None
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


ItemResult = (
    NeedsChoice
    | NeedsReleaseGroupChoice
    | Queued
    | QueueFailed
    | Unavailable
    | Flagged
    | NotFoundItem
    | ItemError
)


@dataclass(frozen=True)
class ChoiceExpired:
    choice_id: str
    status: Literal["expired"] = "expired"


@dataclass(frozen=True)
class ChoseTogether:
    """Several choices made in one go: the outcome of each that was still open, by its
    choice ID, in the order offered. The ones already decided (a swapped row) are left out."""

    results: tuple[tuple[str, ItemResult], ...]
    status: Literal["confirmed"] = "confirmed"


ChooseOutcome = ItemResult | ChoiceExpired | ChoseTogether
"""A Candidate choice queues; a Release group choice continues the request from there; a
choice offered together (`Flow.offer_together`) makes each of its choices still open."""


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
