"""Shared value types, named with GLOSSARY.md terms. Standard library only."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from typing import Literal, Protocol

# --- MusicBrainz ---------------------------------------------------------------


@dataclass(frozen=True)
class CreditedArtist:
    """One artist in an artist credit, with the phrase joining it to the next."""

    artist_id: str
    name: str
    """The name as credited, which can differ from the artist's own name."""
    sort_name: str
    joinphrase: str = ""


@dataclass(frozen=True)
class ArtistCredit:
    """Who a Release or Track is credited to, as MusicBrainz lists them."""

    artists: tuple[CreditedArtist, ...]

    @property
    def name(self) -> str:
        return "".join(a.name + a.joinphrase for a in self.artists)

    @property
    def sort_name(self) -> str:
        return "".join(a.sort_name + a.joinphrase for a in self.artists)

    @property
    def artist_ids(self) -> tuple[str, ...]:
        return tuple(a.artist_id for a in self.artists)


@dataclass(frozen=True)
class Genre:
    """A specific genre (e.g. "art rock") with the votes it has; a source without votes gives
    each genre 1."""

    name: str
    count: int = 1


@dataclass(frozen=True)
class Track:
    """One Track on a Release, in tracklist order."""

    medium: int
    position: int
    title: str
    length_ms: int | None
    recording_id: str
    credit: ArtistCredit | None = None
    media: str | None = None
    """The format of the Track's medium: `CD`, `12" Vinyl`, `Digital Media`…"""
    release_track_id: str | None = None
    """The Release track MBID (`mb_releasetrackid`), distinct from the recording MBID."""
    disctitle: str | None = None
    """The medium's own title, when named."""
    track_alt: str | None = None
    """MusicBrainz track number as printed (e.g. `A1`, `B2` on vinyl)."""
    isrc: str | None = None
    """Recording ISRCs, `;`-joined when a recording carries more than one."""
    work: str | None = None
    work_id: str | None = None
    work_disambiguation: str | None = None
    arrangers: tuple[str, ...] = ()
    composers: tuple[str, ...] = ()
    composer_sort: str | None = None
    lyricists: tuple[str, ...] = ()
    remixers: tuple[str, ...] = ()
    producers: tuple[str, ...] = ()
    conductors: tuple[str, ...] = ()
    engineers: tuple[str, ...] = ()
    mixers: tuple[str, ...] = ()
    directors: tuple[str, ...] = ()
    performers: tuple[tuple[str, str], ...] = ()
    """Performer credits as `(role, artist)` pairs (`role` is `""` when unattributed)."""
    genres: tuple[Genre, ...] = ()
    """The recording's own MusicBrainz genres, if any."""


@dataclass(frozen=True)
class Release:
    """One edition of a Release group, with its full tracklist.

    The fields after `original_date` are for tags only.
    """

    id: str
    title: str
    artist: str
    date: str | None
    country: str | None
    release_group_id: str
    medium_count: int
    tracks: tuple[Track, ...]
    original_date: str | None = None
    """The Release group's first release date: what the Ready folder's year shows."""
    credit: ArtistCredit | None = None
    label: str | None = None
    catalog_number: str | None = None
    catalog_numbers: tuple[str, ...] = ()
    # The type and status fields are plain `str`, not `Literal`s: MusicBrainz adds to these
    # vocabularies, and the values only pass through to tags.
    primary_type: str | None = None
    """The Release group's type: `Album`, `Single`, `EP`…"""
    secondary_types: tuple[str, ...] = ()
    """`Compilation`, `Live`, `Soundtrack`…"""
    status: str | None = None
    """`Official`, `Promotion`, `Bootleg`…"""
    barcode: str | None = None
    asin: str | None = None
    disambiguation: str | None = None
    release_group_title: str | None = None
    release_group_disambiguation: str | None = None
    script: str | None = None
    """ISO 15924 code of the tracklist's script: `Latn`."""
    language: str | None = None
    """ISO 639-3 code of the tracklist's language: `eng`."""
    languages: tuple[str, ...] = ()
    genres: tuple[Genre, ...] = ()
    """The Release's own MusicBrainz genres, as listed (unsorted)."""
    release_group_genres: tuple[Genre, ...] = ()
    """The Release group's MusicBrainz genres, as listed (unsorted)."""

    @property
    def track_count(self) -> int:
        return len(self.tracks)

    @property
    def year(self) -> str | None:
        return self.date[:4] if self.date else None

    @property
    def display_name(self) -> str:
        """`Artist - Title (Year)`, or without the year when MusicBrainz has no date."""
        year = f" ({self.year})" if self.year else ""
        return f"{self.artist} - {self.title}{year}"


@dataclass(frozen=True)
class ReleaseGroup:
    """The abstract album, with every Release (edition) in it."""

    id: str
    title: str
    artist: str
    releases: tuple[Release, ...]


class SearchMode(StrEnum):
    """How strictly a MusicBrainz search reads its terms, strictest first. An empty strict
    search doesn't prove absence; the looser ones come next."""

    EXACT = "exact"
    """Fielded and quoted: `release:"OK Computer" AND artist:"Radiohead"`."""
    UNQUOTED = "unquoted"
    """Fielded, unquoted: any word of each field may match."""
    DISMAX = "dismax"
    """Plain text through MusicBrainz's dismax parser, which forgives typos and syntax."""


@dataclass(frozen=True)
class SearchTerms:
    """What a request names. `query` is free text the model couldn't split into fields."""

    artist: str | None = None
    release: str | None = None
    track: str | None = None
    query: str | None = None


@dataclass(frozen=True)
class ReleaseGroupSummary:
    """A Release group as a search lists it, without its Releases."""

    id: str
    title: str
    artist: str
    first_release_date: str | None
    """Known only for a browsed Release group: a search lists Releases, whose dates are
    those of editions, not of the Release group."""
    score: int
    """MusicBrainz's search score, 0 to 100; 100 for a browsed Release group."""
    disambiguation: str | None = None
    """What tells Release groups of one title apart, e.g. "Blue Album"."""
    primary_type: str | None = None
    """Primary Release group type: "Album", "EP", "Single"…"""
    secondary_types: tuple[str, ...] = ()
    """Secondary Release group types, e.g. ("Soundtrack",) or ("Live",)."""

    @property
    def year(self) -> str | None:
        return self.first_release_date[:4] if self.first_release_date else None


@dataclass(frozen=True)
class RecordingSummary:
    """A recording as a search lists it, with the official album Release groups it is on."""

    id: str
    title: str
    artist: str
    score: int
    release_groups: tuple[ReleaseGroupSummary, ...]
    """Each credited to its Release's artist, which for a compilation isn't the recording's."""
    disambiguation: str | None = None
    """What kind of recording it is when it isn't the plain one: "live, 1997-06-28: …",
    "karaoke", "music video"."""
    release_count: int = 0
    """The Releases of any kind it appears on: the studio recording is on the most."""


@dataclass(frozen=True)
class ArtistSummary:
    id: str
    name: str
    score: int


@dataclass(frozen=True)
class UrlLinks:
    """What MusicBrainz links to a URL (e.g. a Discogs release): its Releases and Release
    groups. Empty when MusicBrainz has no entity with that URL."""

    release_ids: tuple[str, ...] = ()
    release_group_ids: tuple[str, ...] = ()


# --- Discogs -------------------------------------------------------------------

DISCOGS_ATTRIBUTION = "Data provided by Discogs"
"""Shown next to any Discogs data, with the link to its discogs.com page (Discogs' API terms)."""


def discogs_release_url(release_id: str) -> str:
    """The canonical Discogs release URL, the form MusicBrainz's import tools take."""
    return f"https://www.discogs.com/release/{release_id}"


def discogs_master_url(master_id: str) -> str:
    return f"https://www.discogs.com/master/{master_id}"


@dataclass(frozen=True)
class DiscogsHit:
    """An official Discogs release that matches a request: proof it exists elsewhere, and a
    genre source. Only `release_id` and `url` are ever saved (Discogs' API terms)."""

    release_id: str
    title: str
    """As Discogs lists it: `Artist - Title`."""
    year: str | None = None
    country: str | None = None
    formats: tuple[str, ...] = ()
    label: str | None = None
    catalog_number: str | None = None
    master_id: str | None = None
    """The master grouping the editions, when the hit came from one."""
    genres: tuple[str, ...] = ()
    styles: tuple[str, ...] = ()

    @property
    def url(self) -> str:
        return discogs_release_url(self.release_id)

    @property
    def master_url(self) -> str | None:
        return discogs_master_url(self.master_id) if self.master_id else None


# --- Soulseek ------------------------------------------------------------------


def remote_basename(remote_path: str) -> str:
    """The file name at the end of a `\\`-separated Soulseek path."""
    return remote_path.rpartition("\\")[2]


@dataclass(frozen=True)
class SharedFile:
    """One file a Soulseek user shares. `filename` is the full remote path, `\\`-separated."""

    filename: str
    size: int
    extension: str
    """Lowercase, without the dot: `flac`, `mp3`."""
    bit_rate: int | None = None
    bit_depth: int | None = None
    sample_rate: int | None = None
    length_s: int | None = None
    is_variable_bit_rate: bool | None = None

    @property
    def directory(self) -> str:
        return self.filename.rpartition("\\")[0]

    @property
    def basename(self) -> str:
        return remote_basename(self.filename)


@dataclass(frozen=True)
class UploaderStatus:
    """How soon a Soulseek user can send: what orders Candidates within a quality tier."""

    has_free_upload_slot: bool
    queue_length: int
    upload_speed: int
    """Bytes per second, as the user reports it."""

    def sort_key(self) -> tuple[bool, int, int]:
        """Free upload slot first, then the shortest queue, then the fastest upload speed."""
        return (not self.has_free_upload_slot, self.queue_length, -self.upload_speed)


@dataclass(frozen=True)
class UserResponse:
    """What one Soulseek user returned for a search."""

    username: str
    uploader_status: UploaderStatus
    files: tuple[SharedFile, ...]


class QualityTier(StrEnum):
    FLAC_24 = "flac-24"
    FLAC = "flac"
    MP3_320 = "mp3-320"
    MP3_V0 = "mp3-v0"
    MP3_256 = "mp3-256"
    AAC_256 = "aac-256"
    OGG = "ogg"


@dataclass(frozen=True)
class Completeness:
    matched: int
    expected: int
    largest_gap_s: int | None
    extras: tuple[str, ...]
    """Non-audio files in the folder (cue, log, images…), by basename."""


@dataclass(frozen=True)
class Candidate:
    """One Soulseek user's folder that might hold the wanted Release."""

    username: str
    folder: str
    files: tuple[SharedFile, ...]
    tier: QualityTier
    quality: str
    """Display form of the worst file: `FLAC 16-bit / 44.1 kHz`, `MP3 320 CBR`, `FLAC ?-bit`."""
    bit_depth_unknown: bool
    completeness: Completeness
    release: Release
    """The Release this folder completely fits; may differ from the one requested."""
    edition_switched: bool
    uploader_status: UploaderStatus

    @property
    def size(self) -> int:
        return sum(f.size for f in self.files)


@dataclass(frozen=True)
class NearMiss:
    """The closest thing to a Candidate when nothing qualified."""

    username: str
    folder: str
    reason: str


@dataclass(frozen=True)
class RankingPrefs:
    quality: tuple[QualityTier, ...]
    duration_tolerance_s: int = 5
    exact_edition: bool = False


@dataclass(frozen=True)
class Ranking:
    """Qualifying Candidates, best first; `near_miss` is set only when none qualify."""

    candidates: tuple[Candidate, ...]
    near_miss: NearMiss | None


# --- Downloads -----------------------------------------------------------------


@dataclass(frozen=True)
class EnqueueFailure:
    filename: str
    message: str


@dataclass(frozen=True)
class QueuedBatch:
    batch_id: str
    failures: tuple[EnqueueFailure, ...]


class TransferPhase(StrEnum):
    """Where one file's transfer stands. The last eight are final."""

    REQUESTED = "requested"
    QUEUED = "queued"
    QUEUED_LOCALLY = "queued_locally"
    """Waiting on our side, including a failed transfer slskd will retry."""
    QUEUED_REMOTELY = "queued_remotely"
    """Waiting in the uploader's queue."""
    INITIALIZING = "initializing"
    IN_PROGRESS = "in_progress"
    SUCCEEDED = "succeeded"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"
    ERRORED = "errored"
    REJECTED = "rejected"
    REJECTED_QUEUE_FULL = "rejected_queue_full"
    """Rejected only because the uploader's queue was full; worth asking again."""
    ABORTED = "aborted"
    UNKNOWN_FAILURE = "unknown_failure"
    """A final slskd state this client doesn't know; never retried, since only listed
    failures are."""


FINAL_PHASES = frozenset(
    {
        TransferPhase.SUCCEEDED,
        TransferPhase.CANCELLED,
        TransferPhase.TIMED_OUT,
        TransferPhase.ERRORED,
        TransferPhase.REJECTED,
        TransferPhase.REJECTED_QUEUE_FULL,
        TransferPhase.ABORTED,
        TransferPhase.UNKNOWN_FAILURE,
    }
)
RETRYABLE_PHASES = frozenset(
    {TransferPhase.ERRORED, TransferPhase.TIMED_OUT, TransferPhase.REJECTED_QUEUE_FULL}
)
"""Failures worth queueing again from the same Candidate (docs/spec/downloads.md, Failures)."""


@dataclass(frozen=True)
class TransferStatus:
    filename: str
    size: int
    phase: TransferPhase
    bytes_transferred: int
    average_speed: float
    exception: str | None
    transfer_id: str = ""
    """slskd's ID for this transfer, to cancel it."""
    started_at: datetime | None = None
    """When bytes started moving, if they have."""

    @property
    def has_started(self) -> bool:
        return self.started_at is not None or self.bytes_transferred > 0 or self.is_in_progress

    @property
    def is_completed(self) -> bool:
        return self.phase in FINAL_PHASES

    @property
    def is_succeeded(self) -> bool:
        return self.phase is TransferPhase.SUCCEEDED

    @property
    def is_retryable(self) -> bool:
        return self.phase in RETRYABLE_PHASES

    @property
    def is_in_progress(self) -> bool:
        return self.phase is TransferPhase.IN_PROGRESS


@dataclass(frozen=True)
class Download:
    """One Release queued from one Candidate, followed until it is filed or fails."""

    id: str
    batch_id: str
    release: Release
    candidate: Candidate
    staging_subfolder: str
    """Relative to the Staging root."""
    enqueue_failures: tuple[EnqueueFailure, ...]
    queued_at: datetime
    genres: tuple[str, ...] = ()
    """Specific genres, written to the files' genre tag."""
    retries: int = 0
    """How many times the failed files have been re-queued from the same Candidate."""
    arrived: tuple[TransferStatus, ...] = ()
    """Files that succeeded in an earlier batch of this Download; `batch_id` is the latest,
    holding only the files that were retried."""
    track: Track | None = None
    """Set for a single Track: only its file was queued, and it files into its Release's
    folder."""
    missing_flag_id: str | None = None
    """Set for a missing-release override download: `release` is only what was requested, not
    a MusicBrainz Release, so the folder is held in Staging instead of filed."""
    filing_attempts: int = 0
    """How many times in a row filing this Download has failed; at FILING_ATTEMPTS it is held
    in Staging under a `filing-failed` Flag."""
    attempts: int = 1
    """How many Candidates have been tried for the Release, this one included. A fallback is
    a new Download that counts one more."""
    excluded_uploaders: tuple[str, ...] = ()
    """Uploaders that already failed for the Release: a fallback search leaves them out."""
    awaiting_fallback: bool = False
    """It failed, and a fallback shortlist waits for the user's choice."""
    progress_bytes: int = 0
    """Bytes transferred in the latest batch when last checked."""
    progress_at: datetime | None = None
    """When bytes were last seen moving (or the batch was re-queued): what a stall is
    measured from."""
    allow_duplicate: bool = False
    """File it even when the Release is already in the Library (`allow_duplicate`, or
    `file_anyway`): the duplicate checks at filing are skipped."""
    duplicate_of: tuple[Duplicate, ...] = ()
    """Set when filing found the Release already in the Library: the existing copies. The
    Download is held in Staging (the `duplicate` state) until the user discards it or files it
    anyway."""
    pinned_edition: bool = False
    """The user explicitly requested a Release by MBID, so filing must not adopt another
    edition from embedded tags."""
    auto_download: bool = False
    """Queue fallbacks automatically without asking, whether set via config or per-call."""


# --- Flags and Unavailables ------------------------------------------------------

FlagKind = Literal["missing-release", "weak-match", "filing-failed", "thin-genre"]
BLOCKING_FLAG_KINDS: frozenset[FlagKind] = frozenset(
    {"missing-release", "weak-match", "filing-failed"}
)
"""Kinds that hold a Release in Staging until resolved; the rest are advisory."""


def genre_voting_url(release_group_id: str) -> str:
    """Where to vote for a Release group's genres on MusicBrainz."""
    return f"https://musicbrainz.org/release-group/{release_group_id}/tags"


@dataclass(frozen=True)
class Flag:
    """Something that needs manual curation; one per (subject, kind). See docs/spec/state.md."""

    id: str
    kind: FlagKind
    subject: str
    """What the Flag is about: the request as the user named it, or the Staging subfolder
    (relative to the Staging root) of a staged folder."""
    reason: str
    raised_at: datetime
    release: Release | None = None
    """The MusicBrainz Release, when there is one (a weak match)."""
    track: Track | None = None
    staging_subfolder: str | None = None
    """Set when files are held in Staging for this Flag."""
    request: SearchTerms | None = None
    """For a missing Release: the original request, so a retry can resolve it again."""
    genres: tuple[str, ...] = ()
    """The genres it is filed with; for `thin-genre`, the suggested genres to vote for; for
    `missing-release`, the model's suggestion, used once the Release resolves."""
    discogs_id: str | None = None
    discogs_url: str | None = None
    elsewhere_url: str | None = None
    last_tried: datetime | None = None
    attempts: int = 0
    library_paths: tuple[str, ...] = ()
    """`thin-genre`: the filed files of the Release group's Releases, whose `genre` tag a
    retry rewrites."""
    pinned_edition: bool = False
    """The user explicitly pinned this Release by MBID, so unpinned retries must not adopt
    another edition from embedded tags."""
    allow_duplicate: bool = False
    """It holds a Download's staged folder that was queued with `allow_duplicate`: a retry
    files it even when the Release is already in the Library or the Ready folder."""

    @property
    def blocking(self) -> bool:
        return self.kind in BLOCKING_FLAG_KINDS

    @property
    def voting_url(self) -> str | None:
        """`thin-genre`: where to vote for the Release group's genres on MusicBrainz."""
        if self.kind != "thin-genre" or self.release is None:
            return None
        return genre_voting_url(self.release.release_group_id)

    @property
    def name(self) -> str:
        """The Flag as the user knows it: its subject."""
        return self.subject

    @property
    def tried_at(self) -> datetime:
        """When it was last retried, or raised if it never was."""
        return self.last_tried or self.raised_at


@dataclass(frozen=True)
class Unavailable:
    """A Release or single Track nobody shares completely; one per (Release, Track or none)."""

    id: str
    release: Release
    near_miss: NearMiss | None
    first_seen: datetime
    last_tried: datetime
    attempts: int = 1
    track: Track | None = None
    discogs_url: str | None = None

    @property
    def kind(self) -> Literal["unavailable"]:
        return "unavailable"

    @property
    def name(self) -> str:
        """The Release (and single Track) as the user knows it."""
        return self.release.display_name + (f" {self.track.title}" if self.track else "")

    @property
    def tried_at(self) -> datetime:
        """When it was last tried: first seen, or retried since."""
        return self.last_tried


@dataclass(frozen=True)
class GenreOverride:
    """The user accepted a Release group's current genres as enough: no thin-genre Flag."""

    release_group_id: str
    name: str
    """The Release group as the user knows it: `Artist - Title`."""
    saved_at: datetime


# --- Library index (the OpenSubsonic server) ------------------------------------


@dataclass(frozen=True)
class IndexedRelease:
    """A Release as the Library index lists it: the server's album.

    `release_id` is its MusicBrainz Release ID, when the server has one. `path` is whatever the
    server says, if anything; a Duplicate is never identified by it.
    """

    id: str
    """The server's own album ID."""
    title: str
    artist: str
    release_id: str | None = None
    year: int | None = None
    path: str | None = None
    track_count: int | None = None


@dataclass(frozen=True)
class IndexedTrack:
    """A Track as the Library index lists it. `recording_id` is its MusicBrainz recording ID."""

    id: str
    title: str
    artist: str
    album_id: str | None
    """The server's ID of the album it is on."""
    album: str
    recording_id: str | None = None
    path: str | None = None


@dataclass(frozen=True)
class IndexHits:
    """What one Library index search found."""

    releases: tuple[IndexedRelease, ...] = ()
    tracks: tuple[IndexedTrack, ...] = ()


class IndexMode(StrEnum):
    """How the Library index can be asked for a Release, from the capability probe."""

    FAST = "fast"
    """MusicBrainz IDs come back and `search3` matches them: query the IDs directly."""
    PORTABLE = "portable"
    """MusicBrainz IDs come back, but no ID lookup: text search, then compare IDs."""
    NAME_ONLY = "name-only"
    """No sampled album carries an ID: text search; Library hits are `possible` Duplicates."""


@dataclass(frozen=True)
class IndexCapabilities:
    """The capability probe's outcome."""

    mode: IndexMode
    sampled: int
    """Albums sampled."""
    with_release_id: int
    """Sampled albums carrying a MusicBrainz Release ID."""
    recording_id_search: bool = False
    """`search3` also finds a Track by its recording ID (fast path only)."""


# --- Duplicates ------------------------------------------------------------------

DuplicateKind = Literal[
    "same-release", "other-edition", "track-elsewhere", "possible", "downloading", "held"
]
DUPLICATE_KINDS: tuple[DuplicateKind, ...] = (
    "same-release",
    "other-edition",
    "track-elsewhere",
    "possible",
    "downloading",
    "held",
)
"""Strongest first. Only `same-release` stops a request; the rest are put to the user."""


@dataclass(frozen=True)
class Duplicate:
    """A copy of a wanted Release (or Track) already in the Library, being downloaded, or held
    in Staging. See docs/spec/duplicates.md.

    A Library copy is identified by artist, title, its MusicBrainz Release ID and the server's
    album ID; `path` is only what the server says, if anything.
    """

    kind: DuplicateKind
    artist: str
    title: str
    """The Release (the server's album) the copy is on."""
    release_id: str | None = None
    """Its MusicBrainz Release ID, when known."""
    album_id: str | None = None
    """The Library index's own album ID."""
    track: str | None = None
    """`track-elsewhere`, or a `possible` Track: the matching Track's title."""
    path: str | None = None
    """Where the server, or beets, says the copy is. Never what identifies it."""
    download_id: str | None = None
    """`downloading`: the Download."""
    flag_id: str | None = None
    """`held`: the blocking Flag holding it in Staging."""
    flag: FlagKind | None = None
    same_release: bool = False
    """`downloading` or `held`: it is the very Release wanted, not another edition."""


# --- Clock seam ----------------------------------------------------------------


class Clock(Protocol):
    def monotonic(self) -> float: ...
    def now(self) -> datetime: ...
    async def sleep(self, seconds: float) -> None: ...


class SystemClock:
    def monotonic(self) -> float:
        return time.monotonic()

    def now(self) -> datetime:
        return datetime.now(UTC)

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)
