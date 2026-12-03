"""What Flow returns. `server` turns these into tool output."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, get_args

from slskd_mcp.domain import (
    Candidate,
    DiscogsHit,
    Download,
    Duplicate,
    Flag,
    FlagKind,
    GenreOverride,
    Layout,
    NearMiss,
    Release,
    ReleaseGroupSummary,
    SearchTerms,
    TopLevelGenre,
    Track,
    Unavailable,
    genre_voting_url,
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
    genre: str | None = None
    """The model's suggested Top-level genre: taken under auto_download when the fit is
    unclear."""
    genres: tuple[str, ...] = ()
    """The model's suggested specific genres: the last genre source."""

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
class ThinGenre:
    """Advisory, never a choice: no MusicBrainz genre of the Release group has enough votes.
    Saved as a thin-genre Flag (`flag_id`) once the Download is queued."""

    release_group_id: str
    suggested: tuple[str, ...]
    """The genres to vote for, from whichever source filled the gap."""
    flag_id: str | None = None

    @property
    def voting_url(self) -> str:
        return genre_voting_url(self.release_group_id)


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
    top_genre: TopLevelGenre
    """The Top-level genre decided for the Release, saved on the Download when queued."""
    target: str
    """The Library folder the Layout files it in, relative to the Library."""
    track: Track | None = None
    """Set for a single Track: only its file is downloaded from the chosen folder."""
    thin_genre: ThinGenre | None = None
    status: Literal["needs_choice"] = "needs_choice"
    kind: Literal["candidate", "fallback"] = "candidate"
    """`fallback`: the shortlist after a Candidate failed (or was switched away from, or went
    offline), its uploader left out."""


@dataclass(frozen=True)
class GenreChoice:
    choice_id: str
    top_genre: TopLevelGenre


@dataclass(frozen=True)
class NeedsGenreChoice:
    """The Release's Top-level genre is unclear: nothing maps, or Top-level genres tie.
    Choosing one continues where the flow stopped; `remember` learns the fit."""

    release: Release
    question: str
    choices: tuple[GenreChoice, ...]
    genres: tuple[str, ...]
    """The specific genres found, for the `genre` tag."""
    track: Track | None = None
    status: Literal["needs_choice"] = "needs_choice"
    kind: Literal["genre"] = "genre"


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
    """A blocking Flag, saved in state.db. `missing-release`: MusicBrainz has no such Release,
    even after the looser searches, and nothing downloads. `weak-match` (from a retry): beets
    still couldn't match the staged folder."""

    input: str
    reason: str
    hint: str
    flag_id: str
    flag: FlagKind = "missing-release"
    override_choice_id: str | None = None
    """For a missing Release: choose it to download a folder anyway, unchecked."""
    discogs: DiscogsHit | None = None
    """For a missing Release: the official Discogs release that shows it exists elsewhere.
    Shown with "Data provided by Discogs"."""
    status: Literal["flagged"] = "flagged"


@dataclass(frozen=True)
class NeedsOverrideChoice:
    """The Soulseek folders for a Release missing from MusicBrainz, unchecked: nothing to
    check them against. The chosen one is held in Staging under the missing-release Flag."""

    input: str
    question: str
    choices: tuple[CandidateChoice, ...]
    status: Literal["needs_choice"] = "needs_choice"
    kind: Literal["missing_release_override"] = "missing_release_override"


@dataclass(frozen=True)
class DuplicateStopped:
    """The Release is already in the Library (`same-release`): nothing is searched or
    downloaded. Requesting it again with `allow_duplicate` gets it anyway."""

    release: Release
    duplicates: tuple[Duplicate, ...]
    """Strongest first; at least one `same-release`."""
    track: Track | None = None
    status: Literal["duplicate_stopped"] = "duplicate_stopped"


@dataclass(frozen=True)
class DuplicateChoice:
    choice_id: str
    action: Literal["download_anyway"] = "download_anyway"


@dataclass(frozen=True)
class NeedsDuplicateChoice:
    """Something like the Release is already in the Library, on its way, or held in Staging,
    but not the Release itself in the Library. Choosing `download_anyway` searches Soulseek;
    not choosing leaves it."""

    release: Release
    question: str
    choices: tuple[DuplicateChoice, ...]
    duplicates: tuple[Duplicate, ...]
    """Strongest first."""
    track: Track | None = None
    status: Literal["needs_choice"] = "needs_choice"
    kind: Literal["duplicate"] = "duplicate"


@dataclass(frozen=True)
class Queued:
    download: Download
    genre_suggested: bool = False
    """The fit was unclear, so under auto_download the model's suggested Top-level genre was
    taken without asking."""
    thin_genre: ThinGenre | None = None
    status: Literal["queued"] = "queued"


@dataclass(frozen=True)
class UnavailableItem:
    """Nobody shares the Release (or Track) completely: saved as the Unavailable
    `unavailable_id`, to retry later."""

    release: Release
    near_miss: NearMiss | None
    searched: tuple[str, ...]
    unavailable_id: str
    track: Track | None = None
    status: Literal["unavailable"] = "unavailable"


@dataclass(frozen=True)
class OverrideUnavailableItem:
    """Nobody shares a folder for a missing-release override. Not saved as an Unavailable,
    since there is no MusicBrainz Release to retry it by: the missing-release Flag `flag_id`
    stays, and retrying it offers the override again."""

    input: str
    flag_id: str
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
    uploader_offline: bool = False
    """The uploader couldn't be reached to queue the batch: a fallback leaves them out."""
    status: Literal["queue_failed"] = "queue_failed"


ItemResult = (
    NeedsChoice
    | NeedsGenreChoice
    | NeedsDuplicateChoice
    | DuplicateStopped
    | NeedsReleaseGroupChoice
    | NeedsOverrideChoice
    | Queued
    | QueueFailed
    | UnavailableItem
    | OverrideUnavailableItem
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


@dataclass(frozen=True)
class FileFailure:
    filename: str
    reason: str


DownloadState = Literal[
    "in_progress",
    "retrying",
    "stalled",
    "awaiting_fallback",
    "unavailable",
    "filing_failed",
    "filed",
    "flagged",
    "duplicate",
    "failed",
]
"""`retrying`: some files failed and only those were queued again from the same Candidate.
`stalled`: not settled, and no bytes have moved for `stall_after` (started) or
`queue_stall_after` (still queued remotely); never acted on automatically.
`awaiting_fallback`: it failed, and a fallback shortlist waits for a choice.
`unavailable`: it failed, and no other Candidate qualifies, or `max_fallbacks` have failed.
`filing_failed`: every file is in Staging but filing failed. It is tried again on the next
check, up to FILING_ATTEMPTS in a row (then it is `flagged` filing-failed), unless the undo left
files in the Library. `failed`: it failed with no fallback: slskd reported a file done that
isn't in Staging, slskd lost the batch, or a missing-release override download failed.
`duplicate`: at filing, the Release turned out to be in the Library already; it is held in
Staging, neither filed nor deleted until the user picks `discard` or `file_anyway`."""

UNDERWAY: frozenset[DownloadState] = frozenset({"in_progress", "retrying", "stalled"})
"""The states of a Download whose transfers are still running; every other state is settled."""

DownloadAction = Literal["wait", "cancel", "switch", "discard", "file_anyway"]
"""What the user can do about a Download; `wait` is doing nothing."""

ManageAction = Literal["cancel", "switch", "discard", "file_anyway"]
"""`manage_download`'s actions. `discard` and `file_anyway` are for a `duplicate` Download."""


@dataclass(frozen=True)
class Stall:
    """No bytes have moved for `seconds`, past the `threshold` config key."""

    threshold: Literal["stall_after", "queue_stall_after"]
    seconds: float


NoteKind = Literal["quality-mismatch", "path-collision", "staging-leftover"]


@dataclass(frozen=True)
class FilingNote:
    """Something about a filed Download worth telling the user; not a Flag."""

    kind: NoteKind
    message: str
    paths: tuple[Path, ...]


# --- list_pending and manage_pending ---------------------------------------------------

PendingKind = FlagKind | Literal["unavailable", "genre-override"]
PENDING_KINDS: tuple[PendingKind, ...] = (*get_args(FlagKind), "unavailable", "genre-override")
PendingAction = Literal[
    "retry", "dismiss", "override_genre", "remove_override", "set_elsewhere_url"
]


@dataclass(frozen=True)
class Pending:
    """What `list_pending` matched, plus counts per kind of everything waiting."""

    flags: tuple[Flag, ...]
    unavailables: tuple[Unavailable, ...]
    genre_overrides: tuple[GenreOverride, ...]
    counts: dict[PendingKind, int]


@dataclass(frozen=True)
class FiledItem:
    """A retried staged folder was filed into the Library."""

    release: Release
    library_paths: tuple[Path, ...]
    notes: tuple[FilingNote, ...] = ()
    thin_genre: ThinGenre | None = None
    """The Release group has a thin-genre Flag, which now holds these paths."""
    status: Literal["filed"] = "filed"


@dataclass(frozen=True)
class FilingFailedItem:
    """A retried staged folder failed to file, and the undo left files in the Library. Filing
    again would collide with them, so the Flag is dropped: it is not tried again."""

    input: str
    reason: str
    leftovers: tuple[Path, ...]
    status: Literal["filing_failed"] = "filing_failed"


ChooseOutcome = ItemResult | FiledItem | FilingFailedItem | ChoiceExpired | ChoseTogether
"""A Candidate choice queues; a Release group choice continues the request from there; a
genre choice continues the request, or files a retried staged folder; a choice offered
together (`Flow.offer_together`) makes each of its choices still open."""


@dataclass(frozen=True)
class Dismissed:
    entry_id: str
    deleted: Path | None = None
    """The staged folder removed with `delete_files`."""
    status: Literal["dismissed"] = "dismissed"


@dataclass(frozen=True)
class GenreOverridden:
    """The Release group's current genres are accepted as enough: its thin-genre Flag is
    cleared and not raised again. No tags or folders change."""

    release_group_id: str
    name: str
    status: Literal["overridden"] = "overridden"


@dataclass(frozen=True)
class ElsewhereUrlSet:
    """A link showing a missing Release exists elsewhere (found on the web) is saved on its
    missing-release Flag."""

    flag_id: str
    url: str
    status: Literal["elsewhere_url_set"] = "elsewhere_url_set"


@dataclass(frozen=True)
class OverrideRemoved:
    release_group_id: str
    status: Literal["override_removed"] = "override_removed"


@dataclass(frozen=True)
class Retagged:
    """A retried thin-genre Flag's Release group has enough votes now: the Flag cleared, and
    only the `genre` tag of its filed files was rewritten. The folder never moves; a Download
    not yet filed will be tagged with `genres`."""

    release: Release
    genres: tuple[str, ...]
    library_paths: tuple[Path, ...]
    status: Literal["retagged"] = "retagged"


@dataclass(frozen=True)
class StillThin:
    """A retried thin-genre Flag's Release group still has too few genre votes."""

    release: Release
    thin_genre: ThinGenre
    status: Literal["thin_genre"] = "thin_genre"


PendingOutcome = (
    ItemResult
    | FiledItem
    | FilingFailedItem
    | Dismissed
    | GenreOverridden
    | ElsewhereUrlSet
    | OverrideRemoved
    | Retagged
    | StillThin
)
"""A retry leads into the request flow, or files a staged folder; a dismiss removes the entry;
a genre override is saved or removed."""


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
    flag_id: str | None = None
    """The Flag saved in state.db, listed by `list_pending`."""
    detail: str | None = None
    """Why it was flagged, or why filing failed."""
    thin_genre: ThinGenre | None = None
    """A `filed` Download's Release group has a thin-genre Flag."""
    stall: Stall | None = None
    fallback: NeedsChoice | None = None
    """`awaiting_fallback`: the fallback shortlist, handled with `choose`."""
    unavailable: UnavailableItem | None = None
    """`unavailable`: the saved Unavailable, with its near-miss."""
    replaces: str | None = None
    """Under auto_download, a fallback queued in place of the failed Download with this ID."""
    duplicates: tuple[Duplicate, ...] = ()
    """`duplicate`: the copies already in the Library."""
    actions: tuple[DownloadAction, ...] = ()


@dataclass(frozen=True)
class Cancelled:
    """The Download's transfers were cancelled, its Staging folder and record deleted."""

    download_id: str
    deleted: Path | None
    status: Literal["cancelled"] = "cancelled"


@dataclass(frozen=True)
class Discarded:
    """A `duplicate` Download's staged folder and record were deleted."""

    download_id: str
    deleted: Path | None
    status: Literal["discarded"] = "discarded"


ManageDownloadOutcome = Cancelled | NeedsChoice | UnavailableItem | Discarded | DownloadReport
"""`cancel` cancels; `switch` cancels, then offers a fallback shortlist, or the Release is
Unavailable when nothing else qualifies; `discard` deletes a `duplicate` Download;
`file_anyway` files it, reported as `check_downloads` would."""


@dataclass(frozen=True)
class RenderedLayout:
    """A Layout rendered against the sample Release."""

    layout: Layout
    custom_format: str | None
    """The raw beets format; set for `custom` only."""
    example_paths: tuple[str, ...]
    """Where the first Track of each disc lands, relative to the Library."""


@dataclass(frozen=True)
class SuggestedLayout(RenderedLayout):
    reason: str
    """What in the Library's top two folder levels suggested it."""


@dataclass(frozen=True)
class LayoutPreview:
    presets: tuple[RenderedLayout, ...]
    custom: RenderedLayout | None
    """The `custom` format passed in."""
    current: RenderedLayout
    """The Layout in the config; after apply, the new one."""
    suggestion: SuggestedLayout | None
    """None when the Library has no folders to go by."""
    beets_config: dict[str, Any]
    """For a plain beets run: the chosen Layout's, or the current one's when none is chosen."""
    applied: bool
