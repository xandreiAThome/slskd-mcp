"""The MCP server: tools, schemas and annotations. A thin adapter over `flow` and `health`.

The only module that imports `mcp`, and the only place errors become the shared tool error shape.
"""

from __future__ import annotations

import contextlib
import json
import logging
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal, Protocol

import anyio
from mcp.server.mcpserver import MCPServer
from mcp_types import CallToolResult, TextContent, ToolAnnotations
from pydantic import BaseModel, Field

from slskd_mcp import config as config_module
from slskd_mcp import health, version
from slskd_mcp.clients.discogs import Discogs
from slskd_mcp.clients.musicbrainz import MusicBrainz
from slskd_mcp.clients.slskd import Slskd
from slskd_mcp.clients.subsonic import Subsonic
from slskd_mcp.config import Config
from slskd_mcp.domain import (
    DISCOGS_ATTRIBUTION,
    Candidate,
    DiscogsHit,
    Download,
    Duplicate,
    DuplicateKind,
    Flag,
    FlagKind,
    GenreOverride,
    IndexCapabilities,
    IndexMode,
    NearMiss,
    Release,
    ReleaseGroupSummary,
    SystemClock,
    Track,
    Unavailable,
)
from slskd_mcp.errors import (
    AuthRejected,
    ConfigError,
    NotFound,
    ServiceUnavailable,
    SlskdMcpError,
)
from slskd_mcp.filing import Filer
from slskd_mcp.flow import (
    Cancelled,
    ChoiceExpired,
    ChooseOutcome,
    ChoseTogether,
    Discarded,
    Dismissed,
    DownloadAction,
    DownloadReport,
    DownloadState,
    DuplicateStopped,
    ElsewhereUrlSet,
    FiledItem,
    FilingFailedItem,
    FilingNote,
    Flagged,
    Flow,
    GenreOverridden,
    ItemError,
    ItemResult,
    LookupAmbiguous,
    LookupOutcome,
    LookupResolved,
    ManageAction,
    ManageDownloadOutcome,
    NeedsChoice,
    NeedsDuplicateChoice,
    NeedsOverrideChoice,
    NeedsReleaseGroupChoice,
    NoteKind,
    NotFoundItem,
    OverrideRemoved,
    OverrideUnavailableItem,
    PendingAction,
    PendingKind,
    PendingOutcome,
    Queued,
    QueueFailed,
    RequestItem,
    Retagged,
    Services,
    StillThin,
    ThinGenre,
    UnavailableItem,
)
from slskd_mcp.state import Store

INSTRUCTIONS = """\
slskd-mcp finds Releases on Soulseek (through slskd), downloads them into a Staging folder, then \
tags and normalizes filenames into a Ready folder (`Artist - Album (Year)/01 Title.ext`). Moving \
tagged Releases from the Ready folder into the Library is the user's responsibility.

Flow:
0. lookup_release inspects a Release, Release group, or Track in MusicBrainz without searching \
Soulseek, checking duplicates, or writing state. Use it when you need to inspect metadata or a \
tracklist before deciding what to request.
1. request_release with up to 20 items. Clean the user's words into fields first: `artist` and \
`release` for a Release, `artist` and `track` for a single Track (add `release` when the user \
names the Release it is on), or `mbid` for a MusicBrainz Release ID or musicbrainz.org/release/… \
URL (pair with `track` for a single Track on that Release). Omit `artist` when the user only \
gives a Release or Track name, or when a prefix might be \
a franchise, game or show (e.g. soundtracks) rather than the credited artist — don't guess or \
blindly split on `-`. Use `query` only for text you can't split. The server resolves each item \
in MusicBrainz, searches Soulseek and ranks the folders it finds.
2. A `needs_choice` result asks something. kind `release_group`: more than one Release group \
fits, or MusicBrainz has only close matches; ask which one and pass its `choice_id` to \
choose, which continues the request. kind \
`candidate`: the Soulseek folders, recommended first; show the choice (numbered rows with \
quality, completeness, uploader) and the `target` folder in a compact table so the user only \
needs to type the row number, ask, then call choose with the chosen `choice_id`. With several \
items, `table` holds one row per Release (its recommended Candidate) with the Unavailables \
below: show that one numbered table and let the user confirm all rows or swap rows by row \
number. To swap a row, \
choose another `choice_id` from that item's own result; then choose the table's `confirm_id` \
to queue every row not yet decided, in one call. Expand a Release's full shortlist only when \
asked. Choices expire \
after about 30 minutes; if one has expired, run the request again. A single Track downloads \
only its file, tagged into its Release's folder in the Ready folder. If a full-Release request \
supersedes an in-flight single-Track Download, cancel the single-Track Download with \
manage_download(action="cancel").
Before searching Soulseek, each item is checked for duplicates: the Library (through the \
OpenSubsonic server), the Ready folder, Downloads and the Staging folder. `duplicate_stopped`: \
the Release itself is already in the Library or Ready folder, so nothing was downloaded; tell the \
user where (`duplicates`), and request it again with allow_duplicate only if they want a second \
copy. kind `duplicate`: another edition, the same Track on another Release, a possible match by \
name, a Download under way, or a Release held in the Staging folder; show `duplicates`, ask, and \
choose `download_anyway` only if the user wants it. When a `held` duplicate is the same Release, \
suggest resolving its Flag (manage_pending) instead.
`flagged` (missing-release): MusicBrainz has no such Release, so nothing was downloaded; \
follow the hint. If you have web access, search musicbrainz.org directly for the Release URL \
or MBID and retry request_release with `mbid` before telling the user it is missing or \
offering the unchecked Soulseek override. With a `discogs` release, show its link with the \
attribution "Data provided by Discogs". Without one, the hint may say to search the web: if \
you find the Release elsewhere, save the link with manage_pending `set_elsewhere_url` (ids: \
the Flag, url). If the user wants it anyway, offer the missing-release override: call \
manage_pending `download_override` (ids: the Flag) only with user approval to pick a Soulseek \
folder, downloaded unchecked and held in the Staging folder. On a MusicBrainz 503 error, search \
musicbrainz.org directly for the Release URL or MBID and retry request_release with `mbid` \
(keeping `track` for a single Track). `unavailable`: nobody shares it \
completely; it is saved to retry later.
3. check_downloads reports progress. Pass wait_seconds (up to 30) to wait for something to \
finish. Call it again later, or in a later conversation, to follow a Download. A finished \
Download is tagged and moved into the Ready folder in the same call, with no second confirmation: \
report the Ready paths and any notes. `flagged` (weak-match) means beets couldn't match the files \
to the Release confidently, so they were left in the Staging folder for the user to look at. \
`flagged` (filing-failed) means tagging failed 3 times in a row (the Ready folder isn't writable, \
the disk is full): it is no longer tried automatically and the files stay in the Staging folder. \
`awaiting_fallback` means the download failed: show its `fallback` shortlist (other uploaders' \
folders, kind `fallback`) and choose one like a Candidate. Under auto_download the next folder \
is queued instead, reported with `replaces`. `unavailable` means nothing else qualifies, or 3 \
folders failed. `stalled` means no bytes are moving; nothing happens automatically: ask whether \
to wait, cancel or switch (manage_download), and act only on the user's answer. `duplicate` \
means the Release reached the Library or Ready folder meanwhile (`duplicates` shows the existing \
copy): the files are held in the Staging folder until the user picks manage_download `discard` \
(delete them) or `file_anyway` (tag a second copy into the Ready folder). Never pick either \
without asking.
4. Flags and Unavailables are saved. list_pending lists them; manage_pending retries or \
dismisses them, only when the user asks. A retry returns results like request_release. A \
weak-match or a staged missing-release can be retried with the right MusicBrainz Release ID \
(`mbid`); a filing-failed Flag is retried once the user has fixed the cause. Dismissing keeps \
staged files unless delete_files is passed. Responses end with "N Flags, M Unavailables \
waiting" while anything is.
A `thin_genre` advisory (on a Candidate choice, queued Download, tagged Release, or a still-thin \
retry) or a `thin-genre` Flag in `list_pending` is advisory, never a choice: MusicBrainz has too \
few genre votes for the Release group. Always show the clickable MusicBrainz `voting_url` and \
recommend that the user vote for the `suggested_genres` (or their own genres) on MusicBrainz, and \
let them know they can retry the Flag afterwards to re-tag. It is saved as a thin-genre Flag; \
retrying it fetches the votes again and, once there are enough, rewrites only the files' genre \
tag if the Release is still in the Ready folder (otherwise it reports the updated genres and \
clears the Flag without touching the Library). If the user is happy with the genres as they are, \
manage_pending `override_genre` on the Flag (or on the Release group MBID, flagged or not) clears \
it and stops it being raised again for that Release group; `remove_override` (by Release group \
MBID) undoes that.

check_setup diagnoses the setup and works even when the config is broken.
"""


# --- Wiring ----------------------------------------------------------------------

_log = logging.getLogger(__name__)


class LibraryIndexPort(health.SubsonicHealthPort, Protocol):
    """The OpenSubsonic client as check_setup and the probe at start use it."""

    async def capabilities(self) -> IndexCapabilities: ...


class App:
    """Checks the config at each call (reloaded when its file changed) and rebuilds Services
    only when it changed.

    The Flow (with its choices) outlives any rebuild; Downloads live in state.db.
    """

    def __init__(
        self,
        load_config: Callable[[], Config | ConfigError],
        build_services: Callable[[Config], Services],
        health_slskd: Callable[[Config], health.SlskdHealthPort],
        subsonic: Callable[[Config], LibraryIndexPort],
        close: Callable[[], None] = lambda: None,
    ) -> None:
        self._load_config = load_config
        self._close = close
        self._build_services = build_services
        self.health_slskd = health_slskd
        self.subsonic = subsonic
        self._services: Services | None = None
        self.flow = Flow(self.services)

    def config(self) -> Config | ConfigError:
        return self._load_config()

    def refresh(self) -> Config:
        """Load config for a tool call; raise ConfigError when it's broken."""
        loaded = self._load_config()
        if isinstance(loaded, ConfigError):
            raise loaded
        if self._services is None or self._services.config != loaded:
            self._services = self._build_services(loaded)
        return loaded

    def start(self) -> None:
        """Open state.db at server start, applying any pending migration.

        Raises StateTooNew when a newer slskd-mcp wrote it. A broken config doesn't stop the
        server: check_setup reports it, and each other tool returns it as an error.
        """
        with contextlib.suppress(ConfigError):
            self.refresh()

    async def probe_library_index(self) -> None:
        """Run the capability probe once the server is up, so the first request needn't.

        Nothing here stops the server: a broken config, an unreachable server or a name-only
        Library index is logged, and check_setup reports it.
        """
        loaded = self._load_config()
        if isinstance(loaded, ConfigError):
            return
        try:
            probed = await self.subsonic(loaded).capabilities()
        except SlskdMcpError as e:
            _log.warning("OpenSubsonic capability probe failed: %s", e)
            return
        if probed.mode is IndexMode.NAME_ONLY:
            _log.warning(
                "Library index can only match by name; existing albums will show as "
                "`possible` duplicates. Run check_setup for details."
            )

    def close(self) -> None:
        """Release what start and the tool calls opened (the Stores), at shutdown."""
        self._close()

    async def run_poller(self) -> None:
        """Run the in-process background download poller for the MCP server lifespan."""
        await self.flow.run_poller()

    def services(self) -> Services:
        if self._services is None:
            self.refresh()
        assert self._services is not None
        return self._services

    def counts_line(self) -> str | None:
        """The "N Flags, M Unavailables waiting" line, once state.db is open and either count
        isn't zero."""
        if self._services is None:
            return None
        return _counts_line(*self.flow.pending_counts())


def create_app(config_path: Path) -> App:
    clock = SystemClock()
    # One client per connection setting, reused across config reloads: nothing leaks, and the
    # MusicBrainz queue stays process-wide.
    slskd_clients: dict[tuple[str, str], Slskd] = {}
    musicbrainz_clients: dict[str, MusicBrainz] = {}
    discogs_clients: dict[str, Discogs] = {}
    subsonic_clients: dict[tuple[str, str, str, str], Subsonic] = {}
    stores: dict[Path, Store] = {}

    def slskd_for(config: Config) -> Slskd:
        key = (config.slskd.url, config.slskd.api_key)
        if key not in slskd_clients:
            slskd_clients[key] = Slskd.create(url=key[0], api_key=key[1], clock=clock)
        return slskd_clients[key]

    def musicbrainz_for(config: Config) -> MusicBrainz:
        contact = config.musicbrainz.contact
        if contact not in musicbrainz_clients:
            musicbrainz_clients[contact] = MusicBrainz.create(contact=contact, clock=clock)
        return musicbrainz_clients[contact]

    def subsonic_for(config: Config) -> Subsonic:
        # The client keeps the capability probe's outcome, so it lives as long as its settings.
        s = config.opensubsonic
        key = (s.url, s.user, s.password, s.token)
        if key not in subsonic_clients:
            subsonic_clients[key] = Subsonic.create(
                url=s.url, user=s.user, password=s.password, token=s.token
            )
        return subsonic_clients[key]

    def discogs_for(config: Config) -> Discogs | None:
        token = config.discogs.token
        if not token:
            return None
        if token not in discogs_clients:
            discogs_clients[token] = Discogs.create(token=token, clock=clock)
        return discogs_clients[token]

    def store_for(config: Config) -> Store:
        if config.state_db not in stores:
            stores[config.state_db] = Store.open(config.state_db)
        return stores[config.state_db]

    def build_services(config: Config) -> Services:
        # state.db first: a newer one must stop the server before anything writes to the data
        # folder.
        store = store_for(config)
        filer = Filer.create(
            ready=config.ready,
            passthrough=config.beets,
        )
        return Services(
            config=config,
            slskd=slskd_for(config),
            musicbrainz=musicbrainz_for(config),
            filer=filer,
            clock=clock,
            store=store,
            library_index=subsonic_for(config),
            discogs=discogs_for(config),
        )

    def close() -> None:
        for store in stores.values():
            store.close()
        stores.clear()

    watcher = config_module.ConfigWatcher(config_path)
    return App(
        watcher.current,
        build_services,
        slskd_for,
        subsonic_for,
        close,
    )


# --- Output models ---------------------------------------------------------------


class ReleaseOut(BaseModel):
    mbid: str
    artist: str
    title: str
    date: str | None
    country: str | None
    track_count: int


class UploaderOut(BaseModel):
    username: str
    free_upload_slot: bool
    queue_length: int
    upload_speed: int = Field(description="Bytes per second, as the uploader reports it")


class CompletenessOut(BaseModel):
    tracks: str = Field(description="Audio files matched / tracks on the Release, e.g. 14/14")
    largest_duration_gap_s: int | None
    extras: list[str] = Field(description="Non-audio files in the folder (cue, log, images…)")


class CandidateOut(BaseModel):
    choice_id: str
    recommended: bool
    quality: str = Field(description="e.g. 'FLAC 16-bit / 44.1 kHz', 'MP3 320 CBR', 'FLAC ?-bit'")
    tier: str
    completeness: CompletenessOut
    uploader: UploaderOut
    size_bytes: int
    folder: str
    edition_switch: ReleaseOut | None = Field(
        description="Set when the folder fits another edition than the one requested; "
        "that edition is what gets downloaded"
    )


class NearMissOut(BaseModel):
    username: str
    folder: str
    reason: str


class TrackOut(BaseModel):
    title: str
    disc: int
    position: int
    length_s: int | None


class DownloadOut(BaseModel):
    download_id: str
    release: ReleaseOut
    track: TrackOut | None = Field(
        description="Set for a single Track: only its file is downloaded"
    )
    uploader: str
    quality: str
    staging_subfolder: str
    genres: list[str] = Field(description="Specific genres, for the files' genre tag")


class ThinGenreOut(BaseModel):
    """Advisory, never a choice: MusicBrainz has too few genre votes for the Release group."""

    voting_url: str = Field(description="Where to vote for the Release group's genres")
    suggested_genres: list[str] = Field(
        description="Genres to vote for, from whichever source filled the gap"
    )
    flag_id: str | None = Field(
        description="The saved thin-genre Flag; none yet on a Candidate choice, since it is "
        "saved once the Download is queued"
    )


class NeedsChoiceOut(BaseModel):
    status: Literal["needs_choice"] = "needs_choice"
    kind: Literal["candidate", "fallback"] = Field(
        default="candidate",
        description="fallback: the shortlist after a Candidate failed, was switched away from, "
        "or its uploader went offline; uploaders that already failed are left out",
    )
    question: str
    release: ReleaseOut
    track: TrackOut | None = Field(
        description="Set for a single Track: only its file is downloaded from the chosen "
        "folder, and it is filed into the Release's folder"
    )
    target: str = Field(
        description="The Ready-folder subfolder it lands in, e.g. 'Radiohead - OK Computer (1997)'"
    )
    thin_genre: ThinGenreOut | None
    choices: list[CandidateOut]


class DuplicateOut(BaseModel):
    kind: DuplicateKind = Field(
        description="same-release: the Release itself is in the Library; other-edition: "
        "another Release of its Release group is; track-elsewhere: the Track is on another "
        "Release in the Library; possible: a match by name only (no MusicBrainz ID); "
        "downloading: a Download under way or not yet filed; held: held in the Staging "
        "folder under a Flag"
    )
    artist: str
    title: str = Field(description="The Release (the server's album) the copy is on")
    mbid: str | None = Field(description="Its MusicBrainz Release ID, when known")
    album_id: str | None = Field(description="The OpenSubsonic server's album ID")
    track: str | None = Field(description="The matching Track's title, for a Track request")
    path: str | None = Field(description="Where the server or beets says it is, if it says")
    download_id: str | None = Field(description="downloading: the Download")
    flag_id: str | None = Field(description="held: the Flag holding it")
    flag: FlagKind | None
    same_release: bool = Field(
        description="downloading or held: the very Release requested, not another edition"
    )


class DuplicateStoppedOut(BaseModel):
    status: Literal["duplicate_stopped"] = "duplicate_stopped"
    release: ReleaseOut
    track: TrackOut | None
    duplicates: list[DuplicateOut] = Field(description="Strongest first")
    hint: str = (
        "Already in the Library, so nothing was downloaded. Request it again with "
        "allow_duplicate to get a second copy."
    )


class DuplicateChoiceOut(BaseModel):
    choice_id: str
    action: Literal["download_anyway"]


class NeedsDuplicateChoiceOut(BaseModel):
    status: Literal["needs_choice"] = "needs_choice"
    kind: Literal["duplicate"] = "duplicate"
    question: str
    release: ReleaseOut
    track: TrackOut | None
    duplicates: list[DuplicateOut] = Field(description="Strongest first")
    choices: list[DuplicateChoiceOut] = Field(
        description="download_anyway searches Soulseek for it all the same; not choosing leaves it"
    )


class ReleaseGroupChoiceOut(BaseModel):
    choice_id: str
    release_group_mbid: str
    title: str
    artist: str
    primary_type: str | None = Field(
        description='Primary Release group type: "Album", "EP", or "Single"'
    )
    disambiguation: str | None = Field(
        description='What tells Release groups of one title apart, e.g. "Blue Album"'
    )
    first_release_date: str | None = Field(
        description="Only when known: a search gives none, since the dates it lists are "
        "those of single editions"
    )


class NeedsReleaseGroupChoiceOut(BaseModel):
    status: Literal["needs_choice"] = "needs_choice"
    kind: Literal["release_group"] = "release_group"
    input: str
    question: str
    choices: list[ReleaseGroupChoiceOut]


class DiscogsOut(BaseModel):
    """An official Discogs release: show it with its attribution and link (Discogs' terms)."""

    attribution: str = DISCOGS_ATTRIBUTION
    url: str = Field(description="The Discogs release; MusicBrainz import tools take it")
    title: str
    year: str | None
    country: str | None
    formats: list[str]
    label: str | None
    catalog_number: str | None


def _discogs(hit: DiscogsHit | None) -> DiscogsOut | None:
    if hit is None:
        return None
    return DiscogsOut(
        url=hit.url,
        title=hit.title,
        year=hit.year,
        country=hit.country,
        formats=list(hit.formats),
        label=hit.label,
        catalog_number=hit.catalog_number,
    )


class FlaggedOut(BaseModel):
    status: Literal["flagged"] = "flagged"
    flag: FlagKind = Field(
        description="missing-release: MusicBrainz has no such Release, nothing downloaded; "
        "weak-match: beets still couldn't match the staged folder; "
        "filing-failed: filing the staged folder failed again"
    )
    flag_id: str = Field(description="The saved Flag, for list_pending and manage_pending")
    input: str
    reason: str
    hint: str
    discogs: DiscogsOut | None = Field(
        default=None,
        description="missing-release only: the Discogs release showing it exists elsewhere",
    )


class OverrideFolderOut(BaseModel):
    choice_id: str
    recommended: bool
    folder: str
    uploader: UploaderOut
    quality: str
    audio_files: int
    size_bytes: int


class NeedsOverrideChoiceOut(BaseModel):
    status: Literal["needs_choice"] = "needs_choice"
    kind: Literal["missing_release_override"] = "missing_release_override"
    input: str
    question: str
    choices: list[OverrideFolderOut]


class QueuedOut(BaseModel):
    status: Literal["queued"] = "queued"
    download: DownloadOut
    thin_genre: ThinGenreOut | None
    leftover_folder: str | None = Field(
        default=None,
        description="The previous Staging folder if it could not be removed; delete it by hand",
    )


class UnavailableOut(BaseModel):
    status: Literal["unavailable"] = "unavailable"
    unavailable_id: str = Field(description="Saved, to retry later with manage_pending")
    release: ReleaseOut
    track: TrackOut | None
    near_miss: NearMissOut | None
    searched: list[str]
    leftover_folder: str | None = Field(
        default=None,
        description="The previous Staging folder if it could not be removed; delete it by hand",
    )


class OverrideUnavailableOut(BaseModel):
    """Nobody shares a folder for the missing-release override; nothing new is saved."""

    status: Literal["unavailable"] = "unavailable"
    input: str
    flag_id: str = Field(
        description="The missing-release Flag, which stays: call manage_pending download_override "
        "later to search for it again"
    )
    searched: list[str]


class NotFoundOut(BaseModel):
    status: Literal["not_found"] = "not_found"
    input: str
    reason: str


class QueueFailedOut(BaseModel):
    status: Literal["queue_failed"] = "queue_failed"
    reason: str


class ItemErrorOut(BaseModel):
    status: Literal["error"] = "error"
    input: str
    service: str
    message: str


class ExpiredOut(BaseModel):
    status: Literal["expired"] = "expired"
    choice_id: str
    hint: str = "This choice has expired or was already used; run request_release again."


ItemOut = (
    NeedsChoiceOut
    | NeedsDuplicateChoiceOut
    | DuplicateStoppedOut
    | NeedsReleaseGroupChoiceOut
    | NeedsOverrideChoiceOut
    | QueuedOut
    | QueueFailedOut
    | UnavailableOut
    | OverrideUnavailableOut
    | FlaggedOut
    | NotFoundOut
    | ItemErrorOut
)
"""A plain union: the two needs_choice kinds share a `status`, and a discriminator nested by
`kind` puts a non-string entry in the schema's discriminator mapping."""


class ConfirmedRowOut(BaseModel):
    choice_id: str = Field(description="The row's recommended choice_id")
    result: ItemOut


class ConfirmedOut(BaseModel):
    status: Literal["confirmed"] = "confirmed"
    results: list[ConfirmedRowOut] = Field(
        description="One per row still undecided, in table order; swapped rows are left out"
    )


class TableRowOut(BaseModel):
    item: int = Field(description="Index of the item in the request")
    release: ReleaseOut
    track: TrackOut | None
    recommended: CandidateOut
    other_choices: int = Field(
        description="How many more Candidates the item's own result lists, for a swap"
    )


class TableUnavailableOut(BaseModel):
    item: int
    release: ReleaseOut
    track: TrackOut | None
    near_miss: NearMissOut | None


class CombinedTableOut(BaseModel):
    confirm_id: str = Field(
        description="Choose this to queue the recommended Candidate of every row not yet "
        "decided, in one call"
    )
    rows: list[TableRowOut]
    unavailable: list[TableUnavailableOut] = Field(
        description="Releases nobody shares completely, with their near-misses"
    )


class RequestReleaseResult(BaseModel):
    results: list[ItemOut]
    table: CombinedTableOut | None = Field(
        description="Set when several items have a Candidate choice: one row per Release, "
        "to confirm all at once"
    )


class FileFailureOut(BaseModel):
    filename: str
    reason: str


class FilingNoteOut(BaseModel):
    kind: NoteKind
    message: str
    paths: list[str] = Field(
        description="quality-mismatch: the files concerned; path-collision: the existing file, "
        "then ours; staging-leftover: the filed files still in the Staging folder; "
        "edition-adopted: empty; duration-matched: empty"
    )


class StallOut(BaseModel):
    threshold: Literal["stall_after", "queue_stall_after"] = Field(
        description="stall_after: started, but no bytes moving; queue_stall_after: still "
        "queued by the uploader, never started"
    )
    seconds: float = Field(description="How long no bytes have moved")


class DownloadStatusOut(BaseModel):
    download_id: str
    state: DownloadState
    percent: float
    speed: float = Field(description="Bytes per second")
    release: ReleaseOut
    uploader: str
    staging_folder: str
    failures: list[FileFailureOut]
    library_paths: list[str] = Field(description="Where a filed Download's files now are")
    notes: list[FilingNoteOut]
    flag: FlagKind | None = Field(
        description="weak-match: beets couldn't match the files to the Release; "
        "missing-release: a missing-release override download, held unchecked; "
        "filing-failed: filing failed 3 times in a row, so it is no longer tried. Either way "
        "the files stay in the Staging folder"
    )
    flag_id: str | None = Field(description="The saved Flag, for list_pending and manage_pending")
    detail: str | None = Field(description="Why it was flagged, or why filing failed")
    thin_genre: ThinGenreOut | None = Field(
        description="filed: the Release group's genres are thin; its Flag now holds these paths"
    )
    stall: StallOut | None = Field(description="stalled: which threshold, and for how long")
    fallback: NeedsChoiceOut | None = Field(
        description="awaiting_fallback: the fallback shortlist; pass a choice_id to choose"
    )
    unavailable: UnavailableOut | None = Field(
        description="unavailable: no other Candidate qualifies, or max_fallbacks Candidates "
        "failed; saved as an Unavailable"
    )
    replaces: str | None = Field(
        description="Under auto_download, a fallback queued in place of the failed Download "
        "with this ID"
    )
    duplicates: list[DuplicateOut] = Field(description="duplicate: the copy already in the Library")
    actions: list[DownloadAction] = Field(
        description="What manage_download can do with it now; wait means doing nothing"
    )


class CheckDownloadsResult(BaseModel):
    downloads: list[DownloadStatusOut]


class CancelledOut(BaseModel):
    status: Literal["cancelled"] = "cancelled"
    download_id: str
    deleted_folder: str | None = Field(
        description="The Staging folder deleted with its partial files, if there was one"
    )


class DiscardedOut(BaseModel):
    status: Literal["discarded"] = "discarded"
    download_id: str
    deleted_folder: str | None = Field(description="The Staging folder deleted, if it was there")


class ManageDownloadResult(BaseModel):
    result: CancelledOut | NeedsChoiceOut | UnavailableOut | DiscardedOut | DownloadStatusOut = (
        Field(
            description="cancel: cancelled. switch: a fallback shortlist (needs_choice, kind "
            "fallback) to choose from, or unavailable when nothing else qualifies. discard: "
            "discarded. file_anyway: the Download as check_downloads reports it, usually filed"
        )
    )


class RequestOut(BaseModel):
    artist: str | None
    release: str | None
    track: str | None
    query: str | None


class FlagOut(BaseModel):
    flag_id: str
    kind: FlagKind
    blocking: bool = Field(description="Blocking Flags hold files in the Staging folder")
    subject: str
    reason: str
    raised_at: datetime
    last_tried: datetime | None
    attempts: int
    release: ReleaseOut | None
    track: TrackOut | None
    staging_folder: str | None = Field(description="The staged files, when there are any")
    request: RequestOut | None = Field(description="missing-release: the original request")
    discogs_url: str | None
    elsewhere_url: str | None
    voting_url: str | None = Field(description="thin-genre: where to vote for the genres")
    suggested_genres: list[str] = Field(description="thin-genre: genres to vote for")
    library_paths: list[str] = Field(
        description="thin-genre: the filed files whose genre tag a retry rewrites"
    )


class UnavailableEntryOut(BaseModel):
    unavailable_id: str
    release: ReleaseOut
    track: TrackOut | None
    near_miss: NearMissOut | None
    first_seen: datetime
    last_tried: datetime
    attempts: int
    discogs_url: str | None


class GenreOverrideOut(BaseModel):
    release_group_mbid: str
    name: str
    saved_at: datetime


class ListPendingResult(BaseModel):
    flags: list[FlagOut]
    unavailables: list[UnavailableEntryOut]
    genre_overrides: list[GenreOverrideOut]
    counts: dict[str, int] = Field(description="Everything waiting, per kind, whatever the filter")


class FiledOut(BaseModel):
    status: Literal["filed"] = "filed"
    release: ReleaseOut
    library_paths: list[str]
    notes: list[FilingNoteOut]
    thin_genre: ThinGenreOut | None = Field(
        description="The Release group's genres are thin; its Flag now holds these paths"
    )


class FilingFailedOut(BaseModel):
    status: Literal["filing_failed"] = "filing_failed"
    input: str
    reason: str
    leftovers: list[str] = Field(
        description="Files the undo left in the Library: remove them by hand, then re-request"
    )


ChooseOut = ItemOut | FiledOut | FilingFailedOut | ExpiredOut | ConfirmedOut
"""A genre choice can also file a retried staged folder."""


class ChooseResult(BaseModel):
    result: ChooseOut


class DismissedOut(BaseModel):
    status: Literal["dismissed"] = "dismissed"
    entry_id: str
    deleted_folder: str | None = Field(description="The staged folder removed with delete_files")


class OverriddenOut(BaseModel):
    """The Release group's genres are accepted as they are: no thin-genre Flag again."""

    status: Literal["overridden"] = "overridden"
    release_group_mbid: str
    name: str


class ElsewhereUrlSetOut(BaseModel):
    status: Literal["elsewhere_url_set"] = "elsewhere_url_set"
    flag_id: str
    url: str


class OverrideRemovedOut(BaseModel):
    status: Literal["override_removed"] = "override_removed"
    release_group_mbid: str


class RetaggedOut(BaseModel):
    """A thin-genre Flag retried with enough votes now: cleared, and only the genre tag of
    its filed files rewritten; nothing moved."""

    status: Literal["retagged"] = "retagged"
    release: ReleaseOut
    genres: list[str]
    library_paths: list[str] = Field(
        description="The files retagged; empty when nothing is filed yet, and the Download "
        "will be tagged with these genres"
    )


class StillThinOut(BaseModel):
    """A thin-genre Flag retried: still too few votes, so it stays."""

    status: Literal["thin_genre"] = "thin_genre"
    release: ReleaseOut
    thin_genre: ThinGenreOut


PendingOut = (
    ItemOut
    | FiledOut
    | FilingFailedOut
    | DismissedOut
    | OverriddenOut
    | OverrideRemovedOut
    | ElsewhereUrlSetOut
    | RetaggedOut
    | StillThinOut
)


class PendingRowOut(BaseModel):
    entry_id: str
    result: PendingOut


class ManagePendingResult(BaseModel):
    results: list[PendingRowOut]
    table: CombinedTableOut | None = Field(
        description="Set when several retried entries have a Candidate choice: one row each, "
        "to confirm all at once"
    )


class CheckOut(BaseModel):
    name: str
    status: health.Status
    reason: str
    fix: str | None


class CheckSetupResult(BaseModel):
    version: str
    checks: list[CheckOut]


class ErrorDetail(BaseModel):
    kind: Literal["config", "service_unavailable", "auth_rejected", "not_found", "error"]
    message: str
    file: str | None = None
    key: str | None = None
    service: str | None = None


class ToolError(BaseModel):
    error: ErrorDetail


class LookupReleaseGroupOut(BaseModel):
    release_group_mbid: str
    primary_type: str | None = Field(
        description='Primary Release group type: "Album", "EP", or "Single"'
    )
    secondary_types: list[str] = Field(
        description='Secondary Release group types, e.g. ["Soundtrack"], ["Compilation"]'
    )


class LookupResolvedOut(BaseModel):
    status: Literal["resolved"] = "resolved"
    release: ReleaseOut
    release_group: LookupReleaseGroupOut
    track: TrackOut | None = Field(
        description="Matched Track, when `track` was provided in the lookup"
    )
    tracks: list[TrackOut] = Field(description="Full tracklist of the resolved Release")


class ReleaseGroupCandidateOut(BaseModel):
    release_group_mbid: str
    artist: str
    title: str
    primary_type: str | None = Field(
        description='Primary Release group type: "Album", "EP", or "Single"'
    )
    secondary_types: list[str] = Field(
        description='Secondary Release group types, e.g. ["Soundtrack"], ["Compilation"]'
    )
    disambiguation: str | None = Field(
        description='What tells Release groups of one title apart, e.g. "Blue Album"'
    )
    first_release_date: str | None = Field(
        description="Only when known: a search gives none, since the dates it lists are "
        "those of single editions"
    )


class LookupAmbiguousOut(BaseModel):
    status: Literal["ambiguous"] = "ambiguous"
    input: str
    question: str
    candidates: list[ReleaseGroupCandidateOut]


LookupOut = LookupResolvedOut | LookupAmbiguousOut | NotFoundOut | ItemErrorOut


class LookupReleaseResult(BaseModel):
    result: LookupOut


class RequestItemIn(BaseModel):
    mbid: str | None = Field(
        default=None,
        description="A MusicBrainz Release ID, or a musicbrainz.org/release/… URL "
        "(can be paired with track for a single Track)",
    )
    artist: str | None = Field(
        default=None,
        description="The credited artist. Omit when the user only gives a Release or Track name, "
        "or when a prefix might be a franchise, game or show (e.g. soundtracks) rather than the "
        "credited artist — don't guess or blindly split on '-'",
    )
    release: str | None = Field(default=None, description="The Release's title, e.g. 'OK Computer'")
    track: str | None = Field(
        default=None,
        description="A single Track's title: only that file is downloaded, and it is filed "
        "into its Release's folder",
    )
    query: str | None = Field(
        default=None,
        description="Free text, only for what can't be split into the fields above; it goes "
        "to MusicBrainz search as is",
    )
    genres: list[str] = Field(
        default_factory=lambda: list[str](),
        description="Your suggested specific genres: used only when no other source has any",
    )


# --- Conversions -----------------------------------------------------------------


def _release(r: Release) -> ReleaseOut:
    return ReleaseOut(
        mbid=r.id,
        artist=r.artist,
        title=r.title,
        date=r.date,
        country=r.country,
        track_count=r.track_count,
    )


def _candidate(choice_id: str, recommended: bool, c: Candidate) -> CandidateOut:
    return CandidateOut(
        choice_id=choice_id,
        recommended=recommended,
        quality=c.quality,
        tier=c.tier.value,
        completeness=CompletenessOut(
            tracks=f"{c.completeness.matched}/{c.completeness.expected}",
            largest_duration_gap_s=c.completeness.largest_gap_s,
            extras=list(c.completeness.extras),
        ),
        uploader=_uploader(c),
        size_bytes=c.size,
        folder=c.folder,
        edition_switch=_release(c.release) if c.edition_switched else None,
    )


def _uploader(c: Candidate) -> UploaderOut:
    return UploaderOut(
        username=c.username,
        free_upload_slot=c.uploader_status.has_free_upload_slot,
        queue_length=c.uploader_status.queue_length,
        upload_speed=c.uploader_status.upload_speed,
    )


def _track(t: Track | None) -> TrackOut | None:
    if t is None:
        return None
    length = round(t.length_ms / 1000) if t.length_ms is not None else None
    return TrackOut(title=t.title, disc=t.medium, position=t.position, length_s=length)


def _release_group(choice_id: str, g: ReleaseGroupSummary) -> ReleaseGroupChoiceOut:
    return ReleaseGroupChoiceOut(
        choice_id=choice_id,
        release_group_mbid=g.id,
        title=g.title,
        artist=g.artist,
        primary_type=g.primary_type,
        disambiguation=g.disambiguation,
        first_release_date=g.first_release_date,
    )


def _download(d: Download) -> DownloadOut:
    return DownloadOut(
        download_id=d.id,
        release=_release(d.release),
        track=_track(d.track),
        uploader=d.candidate.username,
        quality=d.candidate.quality,
        staging_subfolder=d.staging_subfolder,
        genres=list(d.genres),
    )


def _thin_genre(t: ThinGenre | None) -> ThinGenreOut | None:
    if t is None:
        return None
    return ThinGenreOut(
        voting_url=t.voting_url, suggested_genres=list(t.suggested), flag_id=t.flag_id
    )


def _near_miss(n: NearMiss | None) -> NearMissOut | None:
    return NearMissOut(username=n.username, folder=n.folder, reason=n.reason) if n else None


def _duplicate(d: Duplicate) -> DuplicateOut:
    return DuplicateOut(
        kind=d.kind,
        artist=d.artist,
        title=d.title,
        mbid=d.release_id,
        album_id=d.album_id,
        track=d.track,
        path=d.path,
        download_id=d.download_id,
        flag_id=d.flag_id,
        flag=d.flag,
        same_release=d.same_release,
    )


def _request_item(result: ItemResult) -> ItemOut:
    match result:
        case NeedsChoice():
            return _needs_choice(result)
        case DuplicateStopped():
            return DuplicateStoppedOut(
                release=_release(result.release),
                track=_track(result.track),
                duplicates=[_duplicate(d) for d in result.duplicates],
            )
        case NeedsDuplicateChoice():
            return NeedsDuplicateChoiceOut(
                question=result.question,
                release=_release(result.release),
                track=_track(result.track),
                duplicates=[_duplicate(d) for d in result.duplicates],
                choices=[
                    DuplicateChoiceOut(choice_id=c.choice_id, action=c.action)
                    for c in result.choices
                ],
            )
        case Queued() | QueueFailed():
            return _queue_outcome(result)
        case NeedsReleaseGroupChoice():
            return NeedsReleaseGroupChoiceOut(
                input=result.input,
                question=result.question,
                choices=[_release_group(c.choice_id, c.release_group) for c in result.choices],
            )
        case NeedsOverrideChoice():
            return NeedsOverrideChoiceOut(
                input=result.input,
                question=result.question,
                choices=[
                    OverrideFolderOut(
                        choice_id=c.choice_id,
                        recommended=c.recommended,
                        folder=c.candidate.folder,
                        uploader=_uploader(c.candidate),
                        quality=c.candidate.quality,
                        audio_files=c.candidate.completeness.matched,
                        size_bytes=c.candidate.size,
                    )
                    for c in result.choices
                ],
            )
        case UnavailableItem():
            return _unavailable(result)
        case Flagged():
            return FlaggedOut(
                flag=result.flag,
                flag_id=result.flag_id,
                input=result.input,
                reason=result.reason,
                hint=result.hint,
                discogs=_discogs(result.discogs),
            )
        case OverrideUnavailableItem():
            return OverrideUnavailableOut(
                input=result.input, flag_id=result.flag_id, searched=list(result.searched)
            )
        case NotFoundItem():
            return NotFoundOut(input=result.input, reason=result.reason)
        case ItemError():
            return ItemErrorOut(input=result.input, service=result.service, message=result.message)


def _needs_choice(result: NeedsChoice) -> NeedsChoiceOut:
    return NeedsChoiceOut(
        kind=result.kind,
        question=result.question,
        release=_release(result.release),
        track=_track(result.track),
        target=result.target,
        thin_genre=_thin_genre(result.thin_genre),
        choices=[_candidate(c.choice_id, c.recommended, c.candidate) for c in result.choices],
    )


def _unavailable(result: UnavailableItem) -> UnavailableOut:
    return UnavailableOut(
        unavailable_id=result.unavailable_id,
        release=_release(result.release),
        track=_track(result.track),
        near_miss=_near_miss(result.near_miss),
        searched=list(result.searched),
        leftover_folder=str(result.leftover) if result.leftover else None,
    )


def _manage_download_outcome(
    result: ManageDownloadOutcome,
) -> CancelledOut | NeedsChoiceOut | UnavailableOut | DiscardedOut | DownloadStatusOut:
    match result:
        case Discarded():
            deleted = str(result.deleted) if result.deleted else None
            return DiscardedOut(download_id=result.download_id, deleted_folder=deleted)
        case DownloadReport():
            return _status(result)
        case Cancelled():
            deleted = str(result.deleted) if result.deleted else None
            return CancelledOut(download_id=result.download_id, deleted_folder=deleted)
        case NeedsChoice():
            return _needs_choice(result)
        case UnavailableItem():
            return _unavailable(result)


def _choose_outcome(result: ChooseOutcome) -> ChooseOut:
    match result:
        case ChoiceExpired():
            return ExpiredOut(choice_id=result.choice_id)
        case ChoseTogether():
            return ConfirmedOut(
                results=[
                    ConfirmedRowOut(choice_id=c, result=_request_item(r)) for c, r in result.results
                ]
            )
        case FiledItem() | FilingFailedItem():
            return _filed_outcome(result)
        case _:
            return _request_item(result)


def _combined_table(
    items: Sequence[PendingOut], offer_together: Callable[[list[str]], str]
) -> CombinedTableOut | None:
    """One row per item with a Candidate choice, and the Unavailables below, once several
    items have Candidate choices. `offer_together` holds the choice confirming every row."""
    rows = [
        TableRowOut(
            item=i,
            release=item.release,
            track=item.track,
            recommended=item.choices[0],
            other_choices=len(item.choices) - 1,
        )
        for i, item in enumerate(items)
        if isinstance(item, NeedsChoiceOut) and item.choices
    ]
    if len(rows) < 2:
        return None
    unavailable = [
        TableUnavailableOut(
            item=i, release=item.release, track=item.track, near_miss=item.near_miss
        )
        for i, item in enumerate(items)
        if isinstance(item, UnavailableOut)
    ]
    confirm_id = offer_together([row.recommended.choice_id for row in rows])
    return CombinedTableOut(confirm_id=confirm_id, rows=rows, unavailable=unavailable)


def _render_table(table: CombinedTableOut) -> str:
    lines = ["#  Release  Quality  Tracks  Uploader"]
    for row in table.rows:
        c = row.recommended
        lines.append(
            f"{row.item}  {_row_name(row.release, row.track)}  {c.quality}  "
            f"{c.completeness.tracks}  {c.uploader.username}"
        )
    for u in table.unavailable:
        reason = u.near_miss.reason if u.near_miss else "nobody shares it"
        lines.append(f"{u.item}  {_row_name(u.release, u.track)}  unavailable: {reason}")
    lines.append(f"Confirm every row: choose {table.confirm_id}")
    return "\n".join(lines)


def _row_name(release: ReleaseOut, track: TrackOut | None) -> str:
    name = f"{release.artist} - {release.title}"
    return f"{track.title} ({name})" if track else name


def _queue_outcome(result: Queued | QueueFailed) -> QueuedOut | QueueFailedOut:
    match result:
        case Queued():
            return QueuedOut(
                download=_download(result.download),
                thin_genre=_thin_genre(result.thin_genre),
                leftover_folder=str(result.leftover) if result.leftover else None,
            )
        case QueueFailed():
            return QueueFailedOut(reason=result.reason)


def _status(r: DownloadReport) -> DownloadStatusOut:
    return DownloadStatusOut(
        download_id=r.download.id,
        state=r.state,
        percent=r.percent,
        speed=r.speed,
        release=_release(r.download.release),
        uploader=r.download.candidate.username,
        staging_folder=str(r.path),
        failures=[FileFailureOut(filename=f.filename, reason=f.reason) for f in r.failures],
        library_paths=[str(p) for p in r.library_paths],
        notes=[_note(n) for n in r.notes],
        flag=r.flag,
        flag_id=r.flag_id,
        detail=r.detail,
        thin_genre=_thin_genre(r.thin_genre),
        stall=StallOut(threshold=r.stall.threshold, seconds=r.stall.seconds) if r.stall else None,
        fallback=_needs_choice(r.fallback) if r.fallback else None,
        unavailable=_unavailable(r.unavailable) if r.unavailable else None,
        replaces=r.replaces,
        duplicates=[_duplicate(d) for d in r.duplicates],
        actions=list(r.actions),
    )


def _flag(f: Flag, staging: Path) -> FlagOut:
    r = f.request
    return FlagOut(
        flag_id=f.id,
        kind=f.kind,
        blocking=f.blocking,
        subject=f.subject,
        reason=f.reason,
        raised_at=f.raised_at,
        last_tried=f.last_tried,
        attempts=f.attempts,
        release=_release(f.release) if f.release else None,
        track=_track(f.track),
        staging_folder=str(staging / f.staging_subfolder) if f.staging_subfolder else None,
        request=RequestOut(artist=r.artist, release=r.release, track=r.track, query=r.query)
        if r
        else None,
        discogs_url=f.discogs_url,
        elsewhere_url=f.elsewhere_url,
        voting_url=f.voting_url,
        suggested_genres=list(f.genres) if f.kind == "thin-genre" else [],
        library_paths=list(f.library_paths),
    )


def _unavailable_entry(u: Unavailable) -> UnavailableEntryOut:
    return UnavailableEntryOut(
        unavailable_id=u.id,
        release=_release(u.release),
        track=_track(u.track),
        near_miss=_near_miss(u.near_miss),
        first_seen=u.first_seen,
        last_tried=u.last_tried,
        attempts=u.attempts,
        discogs_url=u.discogs_url,
    )


def _genre_override(o: GenreOverride) -> GenreOverrideOut:
    return GenreOverrideOut(release_group_mbid=o.release_group_id, name=o.name, saved_at=o.saved_at)


def _filed_outcome(result: FiledItem | FilingFailedItem) -> FiledOut | FilingFailedOut:
    match result:
        case FiledItem():
            return FiledOut(
                release=_release(result.release),
                library_paths=[str(p) for p in result.library_paths],
                notes=[_note(n) for n in result.notes],
                thin_genre=_thin_genre(result.thin_genre),
            )
        case FilingFailedItem():
            return FilingFailedOut(
                input=result.input,
                reason=result.reason,
                leftovers=[str(p) for p in result.leftovers],
            )


def _pending_outcome(result: PendingOutcome) -> PendingOut:
    match result:
        case FiledItem() | FilingFailedItem():
            return _filed_outcome(result)
        case Dismissed():
            deleted = str(result.deleted) if result.deleted else None
            return DismissedOut(entry_id=result.entry_id, deleted_folder=deleted)
        case GenreOverridden():
            return OverriddenOut(release_group_mbid=result.release_group_id, name=result.name)
        case OverrideRemoved():
            return OverrideRemovedOut(release_group_mbid=result.release_group_id)
        case ElsewhereUrlSet():
            return ElsewhereUrlSetOut(flag_id=result.flag_id, url=result.url)
        case Retagged():
            return RetaggedOut(
                release=_release(result.release),
                genres=list(result.genres),
                library_paths=[str(p) for p in result.library_paths],
            )
        case StillThin():
            thin = _thin_genre(result.thin_genre)
            assert thin is not None
            return StillThinOut(release=_release(result.release), thin_genre=thin)
        case _:
            return _request_item(result)


def _counts_line(flags: int, unavailables: int) -> str | None:
    """ "N Flags, M Unavailables waiting", when either isn't zero."""
    if not (flags or unavailables):
        return None
    flag_word = "Flag" if flags == 1 else "Flags"
    unavailable_word = "Unavailable" if unavailables == 1 else "Unavailables"
    return f"{flags} {flag_word}, {unavailables} {unavailable_word} waiting"


def _with_line(result: CallToolResult, line: str | None) -> CallToolResult:
    """`result` with `line` ending its text."""
    if line is None:
        return result
    return CallToolResult(
        content=[*result.content, TextContent(type="text", text=line)],
        structured_content=result.structured_content,
        is_error=result.is_error,
    )


def _note(n: FilingNote) -> FilingNoteOut:
    return FilingNoteOut(kind=n.kind, message=n.message, paths=[str(p) for p in n.paths])


def _ok(model: BaseModel, summary: str) -> CallToolResult:
    payload = model.model_dump(mode="json")
    return CallToolResult(
        content=[
            TextContent(type="text", text=summary),
            TextContent(type="text", text=json.dumps(payload)),
        ],
        structured_content=payload,
    )


def _secrets(config: Config) -> list[str]:
    subsonic = config.opensubsonic
    return [config.slskd.api_key, config.discogs.token, subsonic.password, subsonic.token]


def _scrub(result: CallToolResult, secrets: list[str]) -> CallToolResult:
    """Remove secrets from everything a tool returns: the one place this happens."""
    secrets = [x for x in secrets if x]
    if not secrets:
        return result

    def scrub(text: str) -> str:
        for secret in secrets:
            text = text.replace(secret, "***")
        return text

    content = [
        TextContent(type="text", text=scrub(c.text)) if isinstance(c, TextContent) else c
        for c in result.content
    ]
    structured = result.structured_content
    if structured is not None:
        structured = json.loads(scrub(json.dumps(structured)))
    return CallToolResult(content=content, structured_content=structured, is_error=result.is_error)


_SETUP_POINTER = "run `slskd-mcp setup` to create or fix it"
"""Ends every config error's message; `ConfigError.problem` never carries it."""


def _error(e: SlskdMcpError) -> CallToolResult:
    match e:
        case ConfigError():
            message = f"{e.problem}; {_SETUP_POINTER}"
            detail = ErrorDetail(kind="config", message=message, file=e.file, key=e.key)
        case ServiceUnavailable():
            detail = ErrorDetail(kind="service_unavailable", message=str(e), service=e.service)
        case AuthRejected():
            detail = ErrorDetail(kind="auth_rejected", message=str(e), service=e.service)
        case NotFound():
            detail = ErrorDetail(kind="not_found", message=str(e))
        case _:
            detail = ErrorDetail(kind="error", message=str(e))
    where = f" ({detail.key})" if detail.key else ""
    return CallToolResult(
        content=[TextContent(type="text", text=f"Error{where}: {detail.message}")],
        structured_content=ToolError(error=detail).model_dump(mode="json"),
        is_error=True,
    )


def _lookup_outcome(result: LookupOutcome) -> LookupOut:
    match result:
        case LookupResolved():
            tracks = [t for tr in result.tracks if (t := _track(tr)) is not None]
            return LookupResolvedOut(
                release=_release(result.release),
                release_group=LookupReleaseGroupOut(
                    release_group_mbid=result.release_group_mbid,
                    primary_type=result.primary_type,
                    secondary_types=list(result.secondary_types),
                ),
                track=_track(result.track),
                tracks=tracks,
            )
        case LookupAmbiguous():
            return LookupAmbiguousOut(
                input=result.input,
                question=result.question,
                candidates=[
                    ReleaseGroupCandidateOut(
                        release_group_mbid=g.id,
                        artist=g.artist,
                        title=g.title,
                        primary_type=g.primary_type,
                        secondary_types=list(g.secondary_types),
                        disambiguation=g.disambiguation,
                        first_release_date=g.first_release_date,
                    )
                    for g in result.candidates
                ],
            )
        case NotFoundItem():
            return NotFoundOut(input=result.input, reason=result.reason)
        case ItemError():
            return ItemErrorOut(input=result.input, service=result.service, message=result.message)


def _summarize_items(items: Sequence[PendingOut]) -> str:
    counts: dict[str, int] = {}
    for item in items:
        counts[item.status] = counts.get(item.status, 0) + 1
    return ", ".join(f"{n} {s.replace('_', ' ')}" for s, n in counts.items()) or "nothing"


# --- Tools -----------------------------------------------------------------------


def build_server(app: App) -> MCPServer:
    @contextlib.asynccontextmanager
    async def lifespan(_: MCPServer) -> AsyncGenerator[None]:
        # In the background: a slow or unreachable server mustn't hold up the handshake.
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(app.probe_library_index)
            tasks.start_soon(app.run_poller)
            yield
            tasks.cancel_scope.cancel()

    server = MCPServer("slskd-mcp", instructions=INSTRUCTIONS, lifespan=lifespan)

    async def guarded(run: Callable[[], Awaitable[CallToolResult]]) -> CallToolResult:
        secrets: list[str] = []
        try:
            config = app.refresh()
            secrets = _secrets(config)
            result = await run()
        except SlskdMcpError as e:
            result = _error(e)
        return _scrub(_with_line(result, app.counts_line()), secrets)

    @server.tool(
        annotations=ToolAnnotations(
            read_only_hint=True, destructive_hint=False, open_world_hint=True
        ),
    )
    async def lookup_release(
        mbid: Annotated[
            str | None,
            Field(
                description="A MusicBrainz Release ID, or a musicbrainz.org/release/… URL "
                "(can be paired with track to match a single Track)"
            ),
        ] = None,
        artist: Annotated[
            str | None,
            Field(
                description="The credited artist. Omit when the user only gives a Release or "
                "Track name, or when a prefix might be a franchise, game or show (e.g. "
                "soundtracks) rather than the credited artist — don't guess or blindly split "
                "on '-'"
            ),
        ] = None,
        release: Annotated[
            str | None, Field(description="The Release's title, e.g. 'OK Computer'")
        ] = None,
        track: Annotated[
            str | None, Field(description="A single Track's title to resolve and match")
        ] = None,
        query: Annotated[
            str | None,
            Field(
                description="Free text, only for what can't be split into the fields above; "
                "it goes to MusicBrainz search as is"
            ),
        ] = None,
    ) -> Annotated[CallToolResult, LookupReleaseResult]:
        """Inspect a Release, Release group, or Track in MusicBrainz without searching Soulseek,
        checking duplicates, or writing state. Returns the resolved Release (with its Release group
        metadata and full tracklist), an `ambiguous` list of candidate Release groups, `not_found`,
        or `error`."""

        async def run() -> CallToolResult:
            outcome = await app.flow.lookup_release(
                RequestItem(
                    mbid=mbid,
                    artist=artist,
                    release=release,
                    track=track,
                    query=query,
                )
            )
            out = _lookup_outcome(outcome)
            match out:
                case LookupResolvedOut():
                    summary = (
                        f"{out.release.artist} - {out.release.title} "
                        f"({out.release.track_count} tracks)"
                    )
                case LookupAmbiguousOut():
                    summary = f"ambiguous ({len(out.candidates)} Release groups)"
                case _:
                    summary = out.status.replace("_", " ")
            return _ok(LookupReleaseResult(result=out), summary)

        return await guarded(run)

    @server.tool(
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=False, open_world_hint=True
        ),
    )
    async def request_release(
        items: Annotated[
            list[RequestItemIn],
            Field(
                min_length=1,
                max_length=20,
                description="Each item: artist and release, artist and track, an mbid, or a "
                "free-text query",
            ),
        ],
        auto_download: Annotated[
            bool | None,
            Field(description="Queue the top Candidate without asking. Overrides the config."),
        ] = None,
        allow_duplicate: Annotated[
            bool,
            Field(
                description="Get each item even when it is already in the Library, a second "
                "copy filed beside the first. Only when the user asks for one."
            ),
        ] = False,
    ) -> Annotated[CallToolResult, RequestReleaseResult]:
        """Request Releases or single Tracks by fields, MusicBrainz ID or free text. Returns a
        result per item: usually a `needs_choice` (a Release group to pick, or a Candidate
        shortlist to confirm with the user), then pass the chosen choice_id to choose. Several
        Candidate choices also come back as one combined `table`."""

        async def run() -> CallToolResult:
            results = await app.flow.request(
                [
                    RequestItem(
                        mbid=i.mbid,
                        artist=i.artist,
                        release=i.release,
                        track=i.track,
                        query=i.query,
                        genres=tuple(i.genres),
                    )
                    for i in items
                ],
                auto_download=auto_download,
                allow_duplicate=allow_duplicate,
            )
            outs = [_request_item(r) for r in results]
            table = _combined_table(outs, app.flow.offer_together)
            summary = _summarize_items(outs)
            if table is not None:
                summary += "\n" + _render_table(table)
            return _ok(RequestReleaseResult(results=outs, table=table), summary)

        return await guarded(run)

    @server.tool(
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=False, open_world_hint=True
        ),
    )
    async def choose(
        choice_id: Annotated[str, Field(description="A choice_id from a needs_choice result")],
    ) -> Annotated[CallToolResult, ChooseResult]:
        """Continue a request with the user's choice. For a Candidate, this queues its download
        into the Staging folder; for a Release group, the request continues and usually returns a
        Candidate choice; for a combined table's confirm_id, every row not yet decided is queued
        at once (status `confirmed`, a result per row)."""

        async def run() -> CallToolResult:
            result = _choose_outcome(await app.flow.choose(choice_id))
            return _ok(ChooseResult(result=result), result.status.replace("_", " "))

        return await guarded(run)

    @server.tool(
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=False, open_world_hint=True
        ),
    )
    async def check_downloads(
        wait_seconds: Annotated[
            float, Field(ge=0, description="Wait up to this long (max 30) for something to finish")
        ] = 0,
        download_ids: Annotated[
            list[str] | None, Field(description="Only these Downloads; all when omitted")
        ] = None,
    ) -> Annotated[CallToolResult, CheckDownloadsResult]:
        """Report each Download's progress, and tag and file the finished ones into the Library.

        States: in_progress (percent, speed; `replaces` when it is a fallback queued under
        auto_download); retrying (some files failed and only those were queued again from the
        same uploader: failures lists them); stalled (no bytes moving: `stall` says which
        threshold and how long; never acted on automatically, offer wait, cancel or switch);
        awaiting_fallback (it failed: `fallback` is a shortlist of other uploaders' folders to
        choose from); unavailable (it failed and nothing else qualifies, or 3 Candidates
        failed: saved as an Unavailable, reported once); filed (Library paths, plus
        quality-mismatch, path-collision, staging-leftover, edition-adopted and duration-matched
        notes); flagged
        (weak-match, a missing-release override, or filing-failed after 3 failed filings in a row:
        held in the Staging folder and saved as the Flag `flag_id`, reported once); failed (a reason
        per file, with no fallback: slskd reported a file done that never reached the Staging
        folder, slskd lost the batch, or a missing-release override download failed);
        filing_failed (in Staging, but filing failed: see detail; tried again next call unless
        the detail says otherwise); duplicate (the Release reached the Library meanwhile:
        `duplicates` shows the copy; held in Staging until the user picks discard or
        file_anyway). `actions` lists what manage_download can do with each.
        """

        async def run() -> CallToolResult:
            reports = await app.flow.check_downloads(wait_seconds, download_ids)
            outs = [_status(r) for r in reports]
            summary = "; ".join(
                f"{o.release.artist} - {o.release.title}: {o.state} {o.percent:g}%" for o in outs
            )
            return _ok(CheckDownloadsResult(downloads=outs), summary or "no Downloads")

        return await guarded(run)

    @server.tool(
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=True, open_world_hint=True
        ),
    )
    async def manage_download(
        download_id: Annotated[str, Field(description="The dl- ID from check_downloads")],
        action: Annotated[
            ManageAction,
            Field(
                description="cancel: cancel its transfers in slskd, delete its Staging folder "
                "(partial files included) and stop following it. switch: cancel, then offer "
                "a fallback shortlist of other uploaders' folders, handled with choose. "
                "discard (a duplicate Download only): delete its Staging folder and stop "
                "following it. file_anyway (a duplicate Download only): file it beside the "
                "copy already in the Library"
            ),
        ],
    ) -> Annotated[CallToolResult, ManageDownloadResult]:
        """Cancel a Download, switch it to another uploader, or settle a `duplicate` one by
        discarding it or filing it anyway. Usable at any time, for example on a stalled
        Download, but only when the user asks."""

        async def run() -> CallToolResult:
            result = _manage_download_outcome(await app.flow.manage_download(download_id, action))
            what = result.state if isinstance(result, DownloadStatusOut) else result.status
            return _ok(ManageDownloadResult(result=result), what.replace("_", " "))

        return await guarded(run)

    @server.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=True))
    async def check_setup() -> Annotated[CallToolResult, CheckSetupResult]:
        """Check the config, slskd (reachable, key role, Staging folder probe) and the
        OpenSubsonic server (reachable, credentials, the Library index's capability probe).
        Works even when the config is broken."""
        loaded = app.config()
        checks = await health.check_setup(loaded, app.health_slskd, app.subsonic)
        outs = [CheckOut(name=c.name, status=c.status, reason=c.reason, fix=c.fix) for c in checks]
        failed = [c.name for c in checks if c.status == "fail"]
        warned = [c.name for c in checks if c.status == "warn"]
        running_version = version()
        summary = f"failed: {', '.join(failed)}" if failed else "all checks passed"
        if warned:
            summary += f"; warnings: {', '.join(warned)}"
        summary += f" (slskd-mcp {running_version})"
        secrets = _secrets(loaded) if isinstance(loaded, Config) else []
        result = _with_line(
            _ok(CheckSetupResult(version=running_version, checks=outs), summary),
            app.counts_line(),
        )
        return _scrub(result, secrets)

    @server.tool(annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
    async def list_pending(
        kind: Annotated[
            PendingKind | None, Field(description="Only this kind; every kind when omitted")
        ] = None,
        text: Annotated[
            str | None, Field(description="Only entries whose artist, title or subject has this")
        ] = None,
        older_than: Annotated[
            datetime | None,
            Field(description="Only entries first raised or seen before this time (ISO 8601)"),
        ] = None,
    ) -> Annotated[CallToolResult, ListPendingResult]:
        """List what is waiting on the user: Flags (missing-release, weak-match, filing-failed,
        thin-genre), Unavailables and genre overrides, with counts per kind. For thin-genre Flags,
        always show the MusicBrainz `voting_url` and recommend voting for `suggested_genres`. Act
        on them with manage_pending."""

        async def run() -> CallToolResult:
            pending = app.flow.list_pending(kind, text, older_than)
            staging = app.services().config.staging
            result = ListPendingResult(
                flags=[_flag(f, staging) for f in pending.flags],
                unavailables=[_unavailable_entry(u) for u in pending.unavailables],
                genre_overrides=[_genre_override(o) for o in pending.genre_overrides],
                counts={str(k): n for k, n in pending.counts.items()},
            )
            listed = len(result.flags) + len(result.unavailables) + len(result.genre_overrides)
            return _ok(result, f"{listed} listed")

        return await guarded(run)

    @server.tool(
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=True, open_world_hint=True
        ),
    )
    async def manage_pending(
        action: Annotated[
            PendingAction,
            Field(
                description="retry: Unavailables search Soulseek again; missing-release "
                "resolves in MusicBrainz again; weak-match and filing-failed re-import the "
                "staged folder; thin-genre fetches the genre votes again and, once enough, "
                "rewrites only the genre tag. "
                "dismiss: remove the entry. "
                "override_genre: accept a Release group's genres as they are, named by "
                "Release group MBID or by its thin-genre Flag; any thin-genre Flag on it clears "
                "and none is raised again. "
                "remove_override: remove genre overrides, named by Release group MBID. "
                "set_elsewhere_url: save a web link (url) showing a missing-release Flag's "
                "Release exists elsewhere, named by its Flag ID. "
                "download_override: search Soulseek unchecked for a missing-release Flag (named "
                "by its Flag ID), only after searching musicbrainz.org and getting user approval; "
                "returns a shortlist to pick with choose, downloaded and held in the Staging folder"
            ),
        ],
        ids: Annotated[
            list[str] | None,
            Field(
                description="fl-/un- IDs from list_pending; for override_genre, Release "
                "group MBIDs or thin-genre Flag IDs; for remove_override, Release group MBIDs"
            ),
        ] = None,
        kind: Annotated[PendingKind | None, Field(description="Every entry of this kind")] = None,
        all: Annotated[
            bool,
            Field(
                description="Every Flag and Unavailable; for override_genre every thin-genre "
                "Flag, for remove_override every genre override"
            ),
        ] = False,
        last_tried_before: Annotated[
            datetime | None,
            Field(description="retry: only entries not tried since this time (ISO 8601)"),
        ] = None,
        mbid: Annotated[
            str | None,
            Field(
                description="retry of one entry: the MusicBrainz Release ID or URL to resolve "
                "or file it by"
            ),
        ] = None,
        delete_files: Annotated[
            bool,
            Field(description="dismiss: also delete a blocking Flag's staged folder"),
        ] = False,
        url: Annotated[
            str | None,
            Field(description="set_elsewhere_url: the http(s) link found on the web"),
        ] = None,
    ) -> Annotated[CallToolResult, ManagePendingResult]:
        """Retry or dismiss Flags and Unavailables, named by ids, by kind, or all; or save and
        remove genre overrides. Only when the user asks; nothing is retried automatically. A
        retry returns the same results as request_release (so it can lead into choose),
        `filed` for a staged folder, or for a thin-genre Flag `retagged` (enough votes now)
        or `thin_genre` (still too few)."""

        async def run() -> CallToolResult:
            outcomes = await app.flow.manage_pending(
                action,
                ids=ids,
                kind=kind,
                every=all,
                last_tried_before=last_tried_before,
                mbid=mbid,
                delete_files=delete_files,
                url=url,
            )
            rows = [PendingRowOut(entry_id=i, result=_pending_outcome(o)) for i, o in outcomes]
            results = [r.result for r in rows]
            table = _combined_table(results, app.flow.offer_together)
            summary = _summarize_items(results)
            if table is not None:
                summary += "\n" + _render_table(table)
            return _ok(ManagePendingResult(results=rows, table=table), summary)

        return await guarded(run)

    return server
