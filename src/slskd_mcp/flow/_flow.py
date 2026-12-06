"""The request → choose → download workflow, step by step."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shutil
import unicodedata
from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

import anyio

from slskd_mcp.domain import (
    Candidate,
    Download,
    Duplicate,
    Flag,
    FlagKind,
    NearMiss,
    QualityTier,
    QueuedBatch,
    RankingPrefs,
    Release,
    ReleaseGroup,
    ReleaseGroupSummary,
    SearchTerms,
    SharedFile,
    Track,
    TransferStatus,
    Unavailable,
    remote_basename,
)
from slskd_mcp.duplicates import check as check_duplicates
from slskd_mcp.duplicates import in_library, in_ready
from slskd_mcp.errors import (
    AuthRejected,
    FilingFailed,
    InvalidArguments,
    NotFound,
    ServiceUnavailable,
)
from slskd_mcp.filing import (
    Filed,
    ToFile,
    WeakMatch,
    embedded_release_id,
    has_audio_files,
    staged_audio_durations,
    target_folder,
)
from slskd_mcp.flow._elsewhere import check_elsewhere, set_elsewhere_url
from slskd_mcp.flow._genre import (
    GenreFit,
    decide_genre,
    fresh_genres,
    override_genres,
    queued_under,
    raise_thin_genre,
    refresh_thin,
    remove_overrides,
    retry_thin_genre,
    settle_thin_genre,
)
from slskd_mcp.flow._resolve import (
    Wanted,
    find_release_groups,
    find_track,
    match_track,
    release_preference_key,
    soulseek_target,
    track_on,
)
from slskd_mcp.flow._results import (
    PENDING_KINDS,
    UNDERWAY,
    Cancelled,
    CandidateChoice,
    ChoiceExpired,
    ChooseOutcome,
    ChoseTogether,
    Discarded,
    Dismissed,
    DownloadAction,
    DownloadReport,
    DownloadState,
    DuplicateChoice,
    DuplicateStopped,
    FiledItem,
    FileFailure,
    FilingFailedItem,
    FilingNote,
    Flagged,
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
    NotFoundItem,
    OverrideUnavailableItem,
    Pending,
    PendingAction,
    PendingKind,
    PendingOutcome,
    Queued,
    QueueFailed,
    ReleaseGroupChoice,
    RequestItem,
    Stall,
    ThinGenre,
    UnavailableItem,
)
from slskd_mcp.flow._services import Services
from slskd_mcp.flow._text import UUID, is_mbid, plain
from slskd_mcp.genres import Decided, recording_genres_map, track_genres
from slskd_mcp.ids import new_id
from slskd_mcp.ranking import rank, track_file, unaccepted_tier, unchecked

CHOICE_TTL = 30 * 60.0
SETTLED_REPORT_TTL = 24 * 60 * 60.0
SETTLED_REPORT_MAX = 200
ENRICH_TIMEOUT = 10.0
MAX_WAIT = 30.0
POLL_INTERVAL = 2.0
POLLER_FAST_INTERVAL = 5.0
POLLER_FAST_WINDOW = 30.0
POLLER_SLOW_INTERVAL = 30.0
_BACKGROUND_OUTCOME_STATES: frozenset[DownloadState] = frozenset(
    {"filed", "flagged", "unavailable", "duplicate"}
)
_log = logging.getLogger(__name__)
STAGING_RECHECKS = (0.5, 1.0, 2.0)
"""slskd marks a transfer Succeeded slightly before it moves the file; look again briefly."""
FILING_ATTEMPTS = 3
"""Failed filings in a row before a Download is held in Staging under a filing-failed Flag."""

_RELEASE_URL = re.compile(rf"^https?://(?:[\w-]+\.)?musicbrainz\.org/release/({UUID})(?:[/?#].*)?$")
_UNSAFE_PATH_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


STAGED_MISSING_HINT = (
    "The files stay in the Staging folder. Once the Release is in MusicBrainz, retry: the "
    "original request is resolved again, or pass its MusicBrainz Release ID (mbid). Or dismiss "
    "it (delete_files removes the folder)."
)
RETRY_HINT = (
    "The files stay in the Staging folder. Retry with the right MusicBrainz Release ID (mbid), "
    "or dismiss it (delete_files removes the folder)."
)

ALREADY_FILED_HINT = (
    "The files stay in the Staging folder. Dismiss the Flag (delete_files removes the folder), "
    "or retry with another MusicBrainz Release ID (mbid) if this is a different edition."
)

FILING_RETRY_HINT = (
    "The files stay in the Staging folder. Fix the cause (the Library is writable, the disk "
    "has room), then retry, or dismiss it (delete_files removes the folder)."
)

MUSICBRAINZ_503_HINT = (
    "You can search musicbrainz.org directly for the Release URL or MBID and retry "
    "request_release with mbid (or ask the user for the MusicBrainz URL if you have no web "
    "access)."
)

MUSICBRAINZ_503_TRACK_HINT = (
    "You can search musicbrainz.org directly for the Release URL or MBID and retry "
    "request_release with mbid alongside track (or ask the user for the MusicBrainz URL if "
    "you have no web access)."
)


@dataclass(frozen=True)
class _Requeued:
    """The failed files are queued again; `download` now follows the new batch."""

    download: Download


@dataclass(frozen=True)
class _UploaderUnreachable:
    """The failed files couldn't be queued again; the retry is used up."""


@dataclass(frozen=True)
class _Suggestion:
    """The model's genre suggestion for one request item: the last genre source."""

    genres: tuple[str, ...] = ()


@dataclass(frozen=True)
class _Tried:
    """What earlier Candidates for a Release leave to the next: the uploaders to leave out, and
    how many Candidates have failed. See docs/spec/downloads.md, Failures."""

    excluded: tuple[str, ...] = ()
    failed: int = 0
    replaces: str | None = None
    """The failed Download: deleted, with its Staging folder, once the fallback is queued or
    the Release is marked Unavailable."""

    def excluding(self, username: str) -> _Tried:
        if username in self.excluded:
            return self
        return replace(self, excluded=(*self.excluded, username))

    @property
    def is_fallback(self) -> bool:
        return bool(self.excluded)


@dataclass(frozen=True)
class _ContinueWithGroup:
    release_group: ReleaseGroupSummary
    wanted: Wanted
    auto: bool
    suggestion: _Suggestion
    allow_duplicate: bool = False


@dataclass(frozen=True)
class _Search:
    """A resolved Release to search Soulseek for, once its genre is decided."""

    group: ReleaseGroup
    release: Release
    track: Track | None
    auto: bool
    exact_edition: bool
    tried: _Tried = _Tried()
    allow_duplicate: bool = False
    """Skip the duplicate checks, at request and at filing."""
    discogs_url: str | None = None
    pinned_edition: bool = False
    """The user explicitly pinned this Release by MBID."""


@dataclass(frozen=True)
class _QueueCandidate:
    candidate: Candidate
    search: _Search
    genre: GenreFit
    remaining: tuple[Candidate, ...] = ()
    created_at: float | None = None


@dataclass(frozen=True)
class _CachedShortlist:
    """Remaining ranked Candidates from an earlier search, reused on fallback while fresh."""

    candidates: tuple[Candidate, ...]
    created_at: float


@dataclass(frozen=True)
class _SearchAnyway:
    """After a duplicate choice: search Soulseek for the Release all the same."""

    search: _Search
    genre: GenreFit


@dataclass(frozen=True)
class _ChooseEach:
    """Make each of these choices that is still open."""

    choice_ids: tuple[str, ...]


@dataclass(frozen=True)
class _QueueOverride:
    candidate: Candidate
    flag_id: str


_OnChoose = _QueueCandidate | _ContinueWithGroup | _SearchAnyway | _ChooseEach | _QueueOverride


@dataclass(frozen=True)
class _PendingChoice:
    offer_id: str
    """Choices offered together; choosing one withdraws the rest."""
    on_choose: _OnChoose
    expires_at: float


@dataclass(frozen=True)
class _SettledReport:
    report: DownloadReport
    expires_at: float


class Flow:
    """Holds the in-memory choices, which survive a rebuild of Services. Downloads are saved
    in state.db, so they survive a restart too."""

    def __init__(self, services: Callable[[], Services]) -> None:
        self._services = services
        self._choices: dict[str, _PendingChoice] = {}
        self._filing = anyio.Lock()
        self._retrying = anyio.Lock()
        self._settled_reports: dict[str, _SettledReport] = {}
        """Recent final reports of Downloads no longer in state.db, retained for 24 hours
        (capped at 200 entries) so overlapping checks and retries after a timeout still see
        the settled outcome."""
        self._staging_rechecked: set[str] = set()
        """Batch IDs that have already gone through the sleeping STAGING_RECHECKS loop.
        Later checks still inspect Staging once without sleeping, so a slow move recovers."""
        self._falling_back = anyio.Lock()
        self._fallbacks: dict[str, NeedsChoice] = {}
        """By Download ID: the fallback shortlist offered for a failed Download. Held in memory
        like every choice; once its choices expire (or after a restart) it is searched again."""
        self._shortlists: dict[str, _CachedShortlist] = {}
        """By Download ID: remaining ranked Candidates from the search that produced this
        Download, reused on fallback before running a fresh Soulseek search."""
        self._download_locks: dict[str, asyncio.Lock] = {}
        """Per-Download locks serializing the background poller, check_downloads, and
        manage_download."""
        self._background_outcomes: dict[str, DownloadReport] = {}
        """One-time buffer of outcomes produced by the background poller, drained on the next
        check_downloads."""
        self._wake = asyncio.Event()
        """Wakes the background poller when a Download is queued."""

    def _download_lock(self, download_id: str) -> asyncio.Lock:
        lock = self._download_locks.get(download_id)
        if lock is None:
            lock = asyncio.Lock()
            self._download_locks[download_id] = lock
        return lock

    # --- lookup_release ------------------------------------------------------------

    async def lookup_release(self, item: RequestItem) -> LookupOutcome:
        """Stateless, MusicBrainz-only inspection of a Release, Release group, or Track."""
        s = self._services()
        try:
            return await self._lookup_one(s, item)
        except (ServiceUnavailable, AuthRejected) as e:
            message = str(e)
            if (
                isinstance(e, ServiceUnavailable)
                and e.service == "musicbrainz"
                and e.status_code == 503
                and not item.mbid
            ):
                hint = MUSICBRAINZ_503_TRACK_HINT if item.track else MUSICBRAINZ_503_HINT
                message = f"{message}. {hint}"
            return ItemError(item.describe(), e.service, message)

    async def _lookup_one(self, s: Services, item: RequestItem) -> LookupOutcome:
        if item.mbid:
            return await self._lookup_by_mbid(s, item.mbid, track=item.track)
        wanted = Wanted(item.describe(), item.terms)
        if not (item.release or item.track or item.query):
            return NotFoundItem(wanted.input, "name a release, a track or a free-text query")
        find = find_track if item.track else find_release_groups
        found = await find(s.musicbrainz, wanted)
        groups, wanted = found.groups, found.wanted
        if not groups:
            reason = (
                f"MusicBrainz has no official Release matching {_searched_fields(item.terms)}, "
                f"after {_listed(found.tried)}"
            )
            return NotFoundItem(wanted.input, reason)
        if len(groups) > 1 or found.close:
            question = (
                f"MusicBrainz has nothing named exactly {wanted.input}. Did you mean one of these?"
                if found.close
                else f"Which of these did you mean by {wanted.input}?"
            )
            return LookupAmbiguous(wanted.input, question, tuple(groups))
        summary = groups[0]
        target = await soulseek_target(
            s.musicbrainz,
            summary,
            wanted,
            preferred_countries=s.config.musicbrainz.preferred_countries,
        )
        if target is None:
            what = "with this Track " if wanted.terms.track else ""
            return NotFoundItem(
                wanted.input,
                f"MusicBrainz lists no Release {what}in {summary.artist} - {summary.title}",
            )
        release = target.release
        return LookupResolved(
            release=release,
            release_group_mbid=release.release_group_id or summary.id,
            primary_type=release.primary_type or summary.primary_type,
            secondary_types=release.secondary_types or summary.secondary_types,
            tracks=release.tracks,
            track=target.track,
        )

    async def _lookup_by_mbid(
        self, s: Services, text: str, track: str | None = None
    ) -> LookupOutcome:
        mbid = _parse_release_id(text)
        if mbid is None:
            return NotFoundItem(text, "not a MusicBrainz Release ID or release URL")
        release = await s.musicbrainz.lookup_release(mbid)
        if release is None:
            return NotFoundItem(text, "MusicBrainz has no Release with this ID")
        matched_track: Track | None = None
        if track is not None:
            matches = match_track(release, track)
            if len(matches) == 1:
                matched_track = matches[0]
            elif len(matches) > 1:
                titles = ", ".join(t.title for t in matches)
                return NotFoundItem(
                    text,
                    f"Multiple Tracks on {release.artist} - {release.title} match "
                    f"{track!r}: {titles}. Retry with the exact Track title.",
                )
            else:
                listed = ", ".join(t.title for t in release.tracks[:20])
                extra = len(release.tracks) - 20
                suffix = f" (and {extra} more)" if extra > 0 else ""
                return NotFoundItem(
                    text,
                    f"No Track matching {track!r} on {release.artist} - {release.title}. "
                    f"Tracks: {listed}{suffix}",
                )
        return LookupResolved(
            release=release,
            release_group_mbid=release.release_group_id,
            primary_type=release.primary_type,
            secondary_types=release.secondary_types,
            tracks=release.tracks,
            track=matched_track,
        )

    # --- request_release -----------------------------------------------------------

    async def request(
        self,
        items: Sequence[RequestItem],
        auto_download: bool | None = None,
        allow_duplicate: bool = False,
    ) -> list[ItemResult]:
        """`allow_duplicate` requests each item even when it is already in the Library."""
        s = self._services()
        auto = s.config.auto_download if auto_download is None else auto_download
        results: list[ItemResult] = []
        for item in items:
            try:
                results.append(await self._request_one(s, item, auto, allow_duplicate))
            except (ServiceUnavailable, AuthRejected) as e:
                message = str(e)
                if (
                    isinstance(e, ServiceUnavailable)
                    and e.service == "musicbrainz"
                    and e.status_code == 503
                    and not item.mbid
                ):
                    hint = MUSICBRAINZ_503_TRACK_HINT if item.track else MUSICBRAINZ_503_HINT
                    message = f"{message}. {hint}"
                results.append(ItemError(item.describe(), e.service, message))
        return results

    async def _request_one(
        self, s: Services, item: RequestItem, auto: bool, allow_duplicate: bool = False
    ) -> ItemResult:
        suggestion = _Suggestion(item.genres)
        if item.mbid:
            return await self._request_by_mbid(
                s, item.mbid, auto, suggestion, allow_duplicate, track=item.track
            )
        wanted = Wanted(item.describe(), item.terms)
        if not (item.release or item.track or item.query):
            return NotFoundItem(wanted.input, "name a release, a track or a free-text query")

        # 1. Resolve
        find = find_track if item.track else find_release_groups
        found = await find(s.musicbrainz, wanted)
        groups, wanted = found.groups, found.wanted
        if not groups:
            elsewhere = await check_elsewhere(s, item.terms)
            if elsewhere.in_musicbrainz is not None:
                # MusicBrainz links the Discogs release after all.
                summary = elsewhere.in_musicbrainz
                return await self._with_release_group(
                    s,
                    summary,
                    wanted,
                    auto,
                    suggestion,
                    allow_duplicate,
                    discogs_url=elsewhere.hit.url if elsewhere.hit else None,
                )
            hit = elsewhere.hit
            reason = (
                f"MusicBrainz has no official Release matching {_searched_fields(item.terms)}, "
                f"after {_listed(found.tried)}"
            )
            flag = s.store.raise_flag(
                Flag(
                    id=new_id("fl"),
                    kind="missing-release",
                    subject=item.describe(),
                    reason=reason,
                    raised_at=s.clock.now(),
                    request=item.terms,
                    # The model's suggestion, for an override download filed once it resolves.
                    genres=suggestion.genres,
                    # Only the ID and URL are kept (Discogs' API terms).
                    discogs_id=hit.release_id if hit else None,
                    discogs_url=hit.url if hit else None,
                )
            )
            return Flagged(
                wanted.input,
                reason,
                elsewhere.hint,
                flag.id,
                discogs=hit,
            )
        if len(groups) > 1 or found.close:
            question = (
                f"MusicBrainz has nothing named exactly {wanted.input}. Did you mean one of these?"
                if found.close
                else f"Which of these did you mean by {wanted.input}?"
            )
            offered = self._offer_groups(s, groups, wanted, auto, suggestion, allow_duplicate)
            return NeedsReleaseGroupChoice(wanted.input, question, offered)
        return await self._with_release_group(
            s, groups[0], wanted, auto, suggestion, allow_duplicate
        )

    async def _request_by_mbid(
        self,
        s: Services,
        text: str,
        auto: bool,
        suggestion: _Suggestion,
        allow_duplicate: bool = False,
        track: str | None = None,
    ) -> ItemResult:
        mbid = _parse_release_id(text)
        if mbid is None:
            return NotFoundItem(text, "not a MusicBrainz Release ID or release URL")
        release = await s.musicbrainz.lookup_release(mbid)
        if release is None:
            return NotFoundItem(text, "MusicBrainz has no Release with this ID")
        matched_track: Track | None = None
        if track is not None:
            matches = match_track(release, track)
            if len(matches) == 1:
                matched_track = matches[0]
            elif len(matches) > 1:
                titles = ", ".join(t.title for t in matches)
                return NotFoundItem(
                    text,
                    f"Multiple Tracks on {release.artist} - {release.title} match "
                    f"{track!r}: {titles}. Retry with the exact Track title.",
                )
            else:
                listed = ", ".join(t.title for t in release.tracks[:20])
                extra = len(release.tracks) - 20
                suffix = f" (and {extra} more)" if extra > 0 else ""
                return NotFoundItem(
                    text,
                    f"No Track matching {track!r} on {release.artist} - {release.title}. "
                    f"Tracks: {listed}{suffix}",
                )
        # A Release MBID names an edition, so it must match exactly: no other edition is
        # ranked, and the Release group's editions aren't browsed.
        group = ReleaseGroup(
            release.release_group_id,
            release.release_group_title or release.title,
            release.artist,
            (release,),
        )
        search = _Search(
            group,
            release,
            matched_track,
            auto,
            exact_edition=True,
            allow_duplicate=allow_duplicate,
            pinned_edition=True,
        )
        return await self._with_release(s, search, suggestion)

    async def _with_release_group(
        self,
        s: Services,
        summary: ReleaseGroupSummary,
        wanted: Wanted,
        auto: bool,
        suggestion: _Suggestion,
        allow_duplicate: bool = False,
        discogs_url: str | None = None,
    ) -> ItemResult:
        found = await soulseek_target(
            s.musicbrainz,
            summary,
            wanted,
            preferred_countries=s.config.musicbrainz.preferred_countries,
        )
        if found is None:
            what = "with this Track " if wanted.terms.track else ""
            return NotFoundItem(
                wanted.input,
                f"MusicBrainz lists no Release {what}in {summary.artist} - {summary.title}",
            )
        search = _Search(
            found.group,
            found.release,
            found.track,
            auto,
            exact_edition=False,
            allow_duplicate=allow_duplicate,
            discogs_url=discogs_url,
        )
        return await self._with_release(s, search, suggestion)

    async def _with_release(
        self, s: Services, search: _Search, suggestion: _Suggestion
    ) -> ItemResult:
        # 2. Genre: decided before anything downloads.
        genre = await decide_genre(s, search.release, suggestion.genres)
        return await self._unless_duplicate(s, search, genre)

    async def _unless_duplicate(self, s: Services, search: _Search, genre: GenreFit) -> ItemResult:
        """3. The duplicate check, then search Soulseek. The Release in the Library or Ready
        folder stops the item; any other Duplicate is put to the user first."""
        if not search.allow_duplicate:
            found = await check_duplicates(
                s.library_index,
                s.store,
                search.release,
                search.group,
                search.track,
                ready=s.config.ready,
            )
            if any(d.kind == "same-release" for d in found):
                return DuplicateStopped(search.release, tuple(found), search.track)
            if found:
                return self._offer_duplicate(s, search, genre, found)
        return await self._find_on_soulseek(s, search, genre)

    def _offer_duplicate(
        self, s: Services, search: _Search, genre: GenreFit, found: Sequence[Duplicate]
    ) -> NeedsDuplicateChoice:
        [choice_id] = self._hold(s, [_SearchAnyway(search, genre)])
        name = search.track.title if search.track else search.release.display_name
        held = next((d for d in found if d.kind == "held" and d.same_release), None)
        if held is not None:
            question = (
                f"{name} is already held in the Staging folder under the {held.flag} Flag "
                f"{held.flag_id}: resolve that Flag (manage_pending) instead. Download it "
                "again anyway?"
            )
        else:
            question = (
                f"{name} may already be in the Library, Ready folder, on its way, or held in the "
                "Staging folder (see duplicates). Download it anyway?"
            )
        return NeedsDuplicateChoice(
            search.release, question, (DuplicateChoice(choice_id),), tuple(found), search.track
        )

    async def _find_on_soulseek(self, s: Services, search: _Search, genre: GenreFit) -> ItemResult:
        """Search, rank, then offer the shortlist or (under auto_download) queue the top
        Candidate. A fallback (`search.tried`) leaves out the uploaders that already failed,
        and once `max_fallbacks` Candidates have failed the Release is Unavailable unsearched."""
        group, release, track, tried = search.group, search.release, search.track, search.tried
        # 4. Search and 5. Rank
        prefs = RankingPrefs(
            quality=s.config.download.quality,
            duration_tolerance_s=s.config.download.duration_tolerance,
            exact_edition=search.exact_edition,
        )
        searched: list[str] = []
        candidates: tuple[Candidate, ...] = ()
        near_miss = None
        out_of_fallbacks = 0 < tried.failed >= s.config.download.max_fallbacks
        for text in (
            [] if out_of_fallbacks else _search_texts(release, track, group_title=group.title)
        ):
            searched.append(text)
            found = await s.slskd.search(text)
            responses = [r for r in found if r.username not in tried.excluded]
            ranking = await rank(group, release.id, responses, prefs, s.slskd.list_folder)
            candidates = ranking.candidates
            near_miss = near_miss or ranking.near_miss
            if candidates:
                break
        if not candidates:
            return self._unavailable(s, search, genre, near_miss, tuple(searched))

        # 6. Confirm, or queue the top Candidate
        genre = refresh_thin(s, release, genre)
        delivered = await self._deliver_candidates(s, search, genre, candidates)
        if delivered is None:
            return self._unavailable(s, search, genre, near_miss, tuple(searched))
        return delivered

    async def _deliver_candidates(
        self,
        s: Services,
        search: _Search,
        genre: GenreFit,
        candidates: Sequence[Candidate],
        *,
        created_at: float | None = None,
    ) -> ItemResult | None:
        """Under auto_download, queue the first online Candidate and cache the rest.
        Otherwise, offer the shortlist for user choice (carrying the remaining Candidates).
        Returns None when every Candidate's uploader is offline."""
        release, track, tried = search.release, search.track, search.tried
        stamp = s.clock.monotonic() if created_at is None else created_at
        if search.auto:
            for i, candidate in enumerate(candidates):
                queued = await self._queue(
                    s,
                    candidate,
                    track,
                    genre=genre,
                    tried=tried,
                    allow_duplicate=search.allow_duplicate,
                    pinned_edition=search.pinned_edition,
                    auto_download=search.auto,
                )
                if not (isinstance(queued, QueueFailed) and queued.uploader_offline):
                    if isinstance(queued, Queued):
                        rest = tuple(
                            c for c in candidates[i + 1 :] if c.username not in tried.excluded
                        )
                        if rest:
                            self._shortlists[queued.download.id] = _CachedShortlist(rest, stamp)
                    return queued
                tried = tried.excluding(candidate.username)
            return None
        shortlist = candidates[: s.config.download.shortlist_size]
        held = self._hold(
            s,
            [
                _QueueCandidate(
                    c,
                    search,
                    genre,
                    remaining=tuple(x for x in candidates if x != c),
                    created_at=stamp,
                )
                for c in shortlist
            ],
        )
        choices = tuple(
            CandidateChoice(choice_id, c, recommended=i == 0)
            for i, (choice_id, c) in enumerate(zip(held, shortlist, strict=True))
        )
        target = target_folder(release)
        return NeedsChoice(
            release,
            _question(release, track, fallback=tried.is_fallback),
            choices,
            target,
            track,
            genre.thin,
            kind="fallback" if tried.is_fallback else "candidate",
        )

    def _unavailable(
        self,
        s: Services,
        search: _Search,
        genre: GenreFit,
        near_miss: NearMiss | None,
        searched: tuple[str, ...],
    ) -> UnavailableItem:
        """Nothing qualifies: save the Unavailable, counting each Candidate that failed, and
        drop the failed Download this was a fallback for."""
        release, track, tried = search.release, search.track, search.tried
        leftover: Path | None = None
        if tried.replaces is not None:
            _, leftover = self._drop_download(s, tried.replaces)
        now = s.clock.now()
        entry = s.store.save_unavailable(
            Unavailable(
                id=new_id("un"),
                release=release,
                near_miss=near_miss,
                first_seen=now,
                last_tried=now,
                attempts=max(tried.failed, 1),
                track=track,
                discogs_url=search.discogs_url,
            )
        )
        return UnavailableItem(release, near_miss, searched, entry.id, track, leftover=leftover)

    async def _queue_or_fall_back(
        self,
        s: Services,
        candidate: Candidate,
        search: _Search,
        genre: GenreFit,
        remaining: tuple[Candidate, ...] = (),
        created_at: float | None = None,
    ) -> ItemResult:
        """Queue the chosen Candidate. If its uploader has gone offline meanwhile, offer the
        others again, leaving that uploader out."""
        queued = await self._queue(
            s,
            candidate,
            search.track,
            genre=genre,
            tried=search.tried,
            allow_duplicate=search.allow_duplicate,
            pinned_edition=search.pinned_edition,
            auto_download=search.auto,
        )
        if isinstance(queued, Queued) and remaining:
            stamp = s.clock.monotonic() if created_at is None else created_at
            self._shortlists[queued.download.id] = _CachedShortlist(remaining, stamp)
        if isinstance(queued, QueueFailed) and queued.uploader_offline:
            tried = search.tried.excluding(candidate.username)
            return await self._find_on_soulseek(s, replace(search, tried=tried), genre)
        return queued

    def _offer_groups(
        self,
        s: Services,
        groups: Sequence[ReleaseGroupSummary],
        wanted: Wanted,
        auto: bool,
        suggestion: _Suggestion,
        allow_duplicate: bool,
    ) -> tuple[ReleaseGroupChoice, ...]:
        held = self._hold(
            s, [_ContinueWithGroup(g, wanted, auto, suggestion, allow_duplicate) for g in groups]
        )
        return tuple(ReleaseGroupChoice(c, g) for c, g in zip(held, groups, strict=True))

    def offer_together(self, choice_ids: Sequence[str]) -> str:
        """One choice that makes each of `choice_ids` still open when it is chosen: the
        combined table's "confirm all". A row swapped first (another choice of its set made)
        is left as chosen."""
        [choice_id] = self._hold(self._services(), [_ChooseEach(tuple(choice_ids))])
        return choice_id

    def _hold(self, s: Services, options: Sequence[_OnChoose]) -> list[str]:
        """Keep `options` as one set of choices; return the choice ID of each."""
        self._drop_expired(s)
        offer_id = new_id("c")
        expires_at = s.clock.monotonic() + CHOICE_TTL
        choice_ids: list[str] = []
        for option in options:
            choice_id = new_id("c")
            self._choices[choice_id] = _PendingChoice(offer_id, option, expires_at)
            choice_ids.append(choice_id)
        return choice_ids

    def _drop_expired(self, s: Services) -> None:
        now = s.clock.monotonic()
        for choice_id in [c for c, p in self._choices.items() if p.expires_at <= now]:
            del self._choices[choice_id]

    # --- choose ------------------------------------------------------------------

    async def choose(self, choice_id: str) -> ChooseOutcome:
        """Continue where the choice was offered."""
        s = self._services()
        self._drop_expired(s)
        pending = self._choices.get(choice_id)
        if pending is None:
            return ChoiceExpired(choice_id)
        for sibling in [c for c, p in self._choices.items() if p.offer_id == pending.offer_id]:
            del self._choices[sibling]
        match pending.on_choose:
            case _QueueCandidate(candidate, search, genre, remaining, created_at):
                replaces = search.tried.replaces
                if replaces is not None and s.store.download(replaces) is None:
                    return ChoiceExpired(choice_id)  # the failed Download was cancelled
                return await self._queue_or_fall_back(
                    s, candidate, search, genre, remaining, created_at
                )
            case _ContinueWithGroup(group, wanted, auto, suggestion, allow_duplicate):
                return await self._with_release_group(
                    s, group, wanted, auto, suggestion, allow_duplicate
                )
            case _SearchAnyway(search, genre):
                return await self._find_on_soulseek(s, search, genre)
            case _ChooseEach(choice_ids):
                return await self._choose_each(choice_id, choice_ids)
            case _QueueOverride(candidate, flag_id):
                if s.store.flag(flag_id) is None:
                    return ChoiceExpired(choice_id)
                return await self._queue(s, candidate, missing_flag_id=flag_id)

    async def _offer_override(
        self, s: Services, flag: Flag
    ) -> NeedsOverrideChoice | OverrideUnavailableItem:
        """The missing-release override: Soulseek folders for the request, unchecked."""
        terms = flag.request or SearchTerms()
        title = terms.release or terms.track or terms.query or ""
        wanted = Release(
            id="",
            title=title,
            artist=terms.artist or "",
            date=None,
            country=None,
            release_group_id="",
            medium_count=1,
            tracks=(),
        )
        text = plain(" ".join(filter(None, (terms.artist, title))))
        prefs = RankingPrefs(quality=s.config.download.quality)
        candidates = unchecked(wanted, await s.slskd.search(text), prefs)
        if not candidates:
            return OverrideUnavailableItem(flag.subject, flag.id, (text,))
        shortlist = candidates[: s.config.download.shortlist_size]
        held = self._hold(s, [_QueueOverride(c, flag.id) for c in shortlist])
        choices = tuple(
            CandidateChoice(choice_id, c, recommended=i == 0)
            for i, (choice_id, c) in enumerate(zip(held, shortlist, strict=True))
        )
        question = (
            f"MusicBrainz has no {flag.subject}, so these folders can't be checked for "
            "completeness. Which one should be downloaded and held in the Staging folder?"
        )
        return NeedsOverrideChoice(flag.subject, question, choices)

    async def _choose_each(self, choice_id: str, choice_ids: Sequence[str]) -> ChooseOutcome:
        results: list[tuple[str, ItemResult]] = []
        for each in choice_ids:
            if each not in self._choices:
                continue
            outcome = await self.choose(each)
            if isinstance(outcome, ItemResult):
                results.append((each, outcome))
        return ChoseTogether(tuple(results)) if results else ChoiceExpired(choice_id)

    # --- 7. Queue ------------------------------------------------------------------

    async def _queue(
        self,
        s: Services,
        candidate: Candidate,
        track: Track | None = None,
        *,
        genre: GenreFit | None = None,
        missing_flag_id: str | None = None,
        tried: _Tried = _Tried(),
        allow_duplicate: bool = False,
        pinned_edition: bool = False,
        auto_download: bool = False,
    ) -> Queued | QueueFailed:
        """Queue `candidate` (or `track`'s file from it), to be filed under `genre`. With
        `missing_flag_id`, a missing-release override: the folder is held in Staging under
        that Flag, and its genre is decided once MusicBrainz has the Release."""
        release = candidate.release
        subfolder = self._staging_subfolder(s, release)
        if track is not None:
            # The folder fits the Release; only the one file is downloaded from it. It may fit
            # another edition than the one aimed at: find the Track there.
            on_release = track_on(release, {track.recording_id}, track.title)
            if on_release is None:
                return QueueFailed(f"{track.title} isn't on {release.display_name}")
            track = on_release
            files: Sequence[SharedFile] = (track_file(candidate, track),)
        else:
            files = candidate.files
        batch = await _queue_files(s, candidate, files, subfolder)
        if isinstance(batch, QueueFailed):
            return batch
        release_genres = genre.decided.genres if genre else ()
        download_genres = (
            track_genres(track, release_genres) if track is not None else release_genres
        )
        download = Download(
            id=new_id("dl"),
            batch_id=batch.batch_id,
            release=release,
            candidate=candidate,
            staging_subfolder=subfolder,
            enqueue_failures=batch.failures,
            queued_at=s.clock.now(),
            genres=download_genres,
            track=track,
            missing_flag_id=missing_flag_id,
            attempts=tried.failed + 1,
            excluded_uploaders=tried.excluded,
            allow_duplicate=allow_duplicate,
            pinned_edition=pinned_edition,
            auto_download=auto_download,
        )
        leftover: Path | None = None
        if tried.replaces is not None:
            _, leftover = self._drop_download(s, tried.replaces)
        s.store.save_download(download)
        self._wake.set()
        if missing_flag_id is None:
            s.store.clear_unavailables(release.release_group_id, track)
        if genre is None:
            return Queued(download, leftover=leftover)
        return Queued(download, await queued_under(s, release, genre), leftover=leftover)

    def _staging_subfolder(self, s: Services, release: Release) -> str:
        base = _safe_folder_name(release.display_name)
        taken = set(s.store.staging_subfolders())
        # Snapshot Staging via `os.listdir` instead of probing candidate names with `.exists()`:
        # on NFS, `.exists()` caches a negative dentry for the chosen name, which would hide the
        # subfolder from later checks until `acdirmin` expires.
        with suppress(OSError):
            taken.update(os.listdir(s.config.staging))
        name, n = base, 1
        while name in taken:
            n += 1
            name = f"{base} ({n})"
        return name

    # --- check_downloads -----------------------------------------------------------

    def _drop_expired_settled(self, s: Services) -> None:
        now = s.clock.monotonic()
        for download_id in [k for k, v in self._settled_reports.items() if v.expires_at <= now]:
            del self._settled_reports[download_id]

    def _settled_report(self, s: Services, download_id: str) -> DownloadReport | None:
        self._drop_expired_settled(s)
        entry = self._settled_reports.get(download_id)
        return entry.report if entry is not None else None

    def _remember_settled(self, s: Services, download_id: str, report: DownloadReport) -> None:
        self._drop_expired_settled(s)
        self._settled_reports.pop(download_id, None)
        while len(self._settled_reports) >= SETTLED_REPORT_MAX:
            del self._settled_reports[next(iter(self._settled_reports))]
        self._settled_reports[download_id] = _SettledReport(
            report, s.clock.monotonic() + SETTLED_REPORT_TTL
        )

    async def check_downloads(
        self, wait_seconds: float = 0, download_ids: Sequence[str] | None = None
    ) -> list[DownloadReport]:
        s = self._services()
        retained: dict[str, DownloadReport] = {}
        if download_ids is None:
            downloads = s.store.downloads()
        else:
            downloads: list[Download] = []
            unknown: list[str] = []
            for i in download_ids:
                if (d := s.store.download(i)) is not None:
                    downloads.append(d)
                elif (cached := self._settled_report(s, i)) is not None:
                    retained[i] = cached
                elif (buffered := self._background_outcomes.get(i)) is not None:
                    retained[i] = buffered
                else:
                    unknown.append(i)
            if unknown:
                raise NotFound(f"no Download with ID {', '.join(unknown)}")

        deadline = s.clock.monotonic() + min(max(wait_seconds, 0), MAX_WAIT)
        while True:
            # A retry replaces a Download with one following the new batch.
            downloads = [s.store.download(d.id) or d for d in downloads]
            live_reports = {d.id: await self._report(s, d) for d in downloads}
            if download_ids is None:
                buffered = list(self._background_outcomes.values())
                self._background_outcomes.clear()
                for outcome in buffered:
                    did = outcome.download.id
                    if did in live_reports:
                        live = live_reports[did]
                        if outcome.replaces is not None and live.replaces is None:
                            live_reports[did] = replace(
                                live,
                                replaces=outcome.replaces,
                                failures=live.failures or outcome.failures,
                            )
                    else:
                        live_reports[did] = outcome
                reports = list(live_reports.values())
            else:
                for i in download_ids:
                    outcome = self._background_outcomes.pop(i, None)
                    if outcome is None:
                        continue
                    if i in live_reports:
                        live = live_reports[i]
                        if outcome.replaces is not None and live.replaces is None:
                            live_reports[i] = replace(
                                live,
                                replaces=outcome.replaces,
                                failures=live.failures or outcome.failures,
                            )
                    elif i not in retained:
                        retained[i] = outcome
                reports = [
                    live_reports[i] if i in live_reports else retained[i] for i in download_ids
                ]
            settled = any(r.state not in UNDERWAY for r in reports)
            remaining = deadline - s.clock.monotonic()
            if settled or remaining <= 0 or not downloads:
                return reports
            # A fallback queued under auto_download is followed in place of the failed one.
            downloads = [r.download for r in live_reports.values()]
            await s.clock.sleep(min(POLL_INTERVAL, remaining))

    # --- Background poller -----------------------------------------------------------

    def _pollable_downloads(self, s: Services) -> list[Download]:
        """Downloads that the background poller should check (excludes user-held states)."""
        return [d for d in s.store.downloads() if not d.duplicate_of and not d.awaiting_fallback]

    def poll_interval_for_active(self) -> float | None:
        """Current poller sleep interval in seconds, or None when idle (no active Downloads)."""
        s = self._services()
        active = self._pollable_downloads(s)
        if not active:
            return None
        latest_queued = max(d.queued_at for d in active)
        age = (s.clock.now() - latest_queued).total_seconds()
        return POLLER_FAST_INTERVAL if age < POLLER_FAST_WINDOW else POLLER_SLOW_INTERVAL

    async def poll_once(self) -> list[DownloadReport]:
        """Run one background poll pass over all active Downloads, buffering any outcomes."""
        s = self._services()
        reports: list[DownloadReport] = []
        for d in self._pollable_downloads(s):
            async with self._download_lock(d.id):
                current = s.store.download(d.id)
                if current is None or current.duplicate_of or current.awaiting_fallback:
                    continue
                report = await self._report_unlocked(s, current)
            reports.append(report)
            if report.replaces is not None or report.state in _BACKGROUND_OUTCOME_STATES:
                self._background_outcomes[report.download.id] = report
        return reports

    async def run_poller(self) -> None:
        """In-process background poller: sleeps on an Event when idle (zero CPU, zero HTTP),
        and polls active Downloads at 5s for the first 30s after queueing then 30s."""
        while True:
            self._wake.clear()
            try:
                interval = self.poll_interval_for_active()
            except Exception as e:
                _log.debug("Background poller waiting (services unavailable): %s", e)
                await self._wake.wait()
                continue
            if interval is None:
                await self._wake.wait()
                continue
            sleep_task = asyncio.create_task(self._services().clock.sleep(interval))
            wake_task = asyncio.create_task(self._wake.wait())
            done, pending = await asyncio.wait(
                {sleep_task, wake_task}, return_when=asyncio.FIRST_COMPLETED
            )
            for task in pending:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
            for task in done:
                task.result()
            if self._wake.is_set():
                # A new Download was queued; re-evaluate cadence immediately.
                continue
            try:
                await self.poll_once()
            except Exception as e:
                _log.warning("Background poll failed: %s", e)

    async def _report(self, s: Services, d: Download) -> DownloadReport:
        async with self._download_lock(d.id):
            if (settled := self._settled_report(s, d.id)) is not None:
                return settled
            current = s.store.download(d.id)
            if current is None:
                return _settled(d, s.config.staging / d.staging_subfolder, "failed")
            return await self._report_unlocked(s, current)

    async def _report_unlocked(self, s: Services, d: Download) -> DownloadReport:
        folder = s.config.staging / d.staging_subfolder
        if d.duplicate_of:
            return _duplicate_report(d, folder)
        if d.awaiting_fallback:
            return await self._fall_back(s, d, folder, ())
        latest = await s.slskd.batch_status(d.batch_id)
        if latest is None:
            failure = FileFailure("*", "slskd no longer knows this batch")
            return DownloadReport(
                d,
                "failed",
                percent=0.0,
                speed=0.0,
                path=folder,
                failures=(failure,),
                actions=("cancel",),
            )

        every_file = [*d.arrived, *latest]
        total = sum(t.size for t in every_file) or 1
        done = sum(t.bytes_transferred for t in every_file)
        percent = round(100 * done / total, 1)
        speed = sum(t.average_speed for t in every_file if t.is_in_progress)
        if not all(t.is_completed for t in latest):
            stall = self._stall(s, d, latest)
            if stall is not None:
                return DownloadReport(
                    d,
                    "stalled",
                    percent=percent,
                    speed=speed,
                    path=folder,
                    stall=stall,
                    actions=("wait", *_actions(d)),
                )
            underway: DownloadState = "retrying" if d.retries else "in_progress"
            return DownloadReport(
                d, underway, percent=percent, speed=speed, path=folder, actions=_actions(d)
            )

        failed = [t for t in latest if not t.is_succeeded]
        failures = [
            FileFailure(remote_basename(f.filename), f"not queued: {f.message}")
            for f in d.enqueue_failures
        ]
        failures += [_transfer_failure(t) for t in failed]
        succeeded = [*d.arrived, *(t for t in latest if t.is_succeeded)]
        recheck = d.batch_id not in self._staging_rechecked
        unmoved = await self._missing_from_staging(s, folder, succeeded, recheck=recheck)
        if unmoved:
            self._staging_rechecked.add(d.batch_id)
        else:
            self._staging_rechecked.discard(d.batch_id)
        failures += unmoved
        if (
            failed
            and not d.enqueue_failures
            and not unmoved
            and all(t.is_retryable for t in failed)
            and d.retries < s.config.download.retry_failed_files
        ):
            retry = await self._retry(s, d, latest)
            if isinstance(retry, _Requeued):
                return DownloadReport(
                    retry.download,
                    "retrying",
                    percent=percent,
                    speed=0.0,
                    path=folder,
                    failures=tuple(failures),
                    actions=_actions(retry.download),
                )
        if failures and (unmoved or d.missing_flag_id is not None):
            # A file slskd never moved into Staging fails again from any uploader, and an
            # override download has no MusicBrainz Release to rank another Candidate by: no
            # fallback. When nothing is unmoved (terminal failure), clean up Staging.
            leftover = None
            if not unmoved and not s.store.staging_subfolder_in_use(
                d.staging_subfolder, exclude_download_id=d.id
            ):
                _, leftover = _remove_staging_dir(folder, staging_root=s.config.staging)
            return DownloadReport(
                d,
                "failed",
                percent=percent,
                speed=0.0,
                path=folder,
                notes=_staging_leftover_notes(leftover),
                failures=tuple(failures),
                actions=("cancel",),
            )
        if failures:
            return await self._fall_back(s, d, folder, tuple(failures))
        if d.missing_flag_id is not None:
            return self._hold_unchecked(s, d, d.missing_flag_id, folder)
        return await self._file(s, d, folder)

    def _hold_unchecked(
        self, s: Services, d: Download, flag_id: str, folder: Path
    ) -> DownloadReport:
        """A missing-release override arrived: nothing to file it by, so the staged folder
        becomes the Flag's subject and stays in Staging. Reported once."""
        s.store.delete_download(d.id)
        reason = "Held in the Staging folder unchecked: MusicBrainz has no such Release"
        flag = s.store.flag(flag_id)
        if flag is not None:
            s.store.save_flag(
                replace(flag, subject=d.staging_subfolder, staging_subfolder=d.staging_subfolder)
            )
        detail = (
            f"{reason}. Once it is in MusicBrainz, retry the Flag to file it (with its mbid, if "
            "the request alone doesn't find it)"
        )
        report = _flagged_report(d, folder, "missing-release", flag_id, detail)
        self._remember_settled(s, d.id, report)
        return report

    # --- Stalled ---------------------------------------------------------------------

    def _stall(self, s: Services, d: Download, latest: Sequence[TransferStatus]) -> Stall | None:
        """No bytes have moved in the latest batch for `stall_after` (once any transfer has
        started) or `queue_stall_after` (still queued). Measured from the latest of when it was
        queued, when bytes were last seen moving, and when slskd started a transfer."""
        now = s.clock.now()
        moved = sum(t.bytes_transferred for t in latest)
        if moved > d.progress_bytes:
            # Saved on its own, so a retry made meanwhile isn't overwritten.
            s.store.record_progress(d.id, moved, now)
            return None
        since = max(
            [d.queued_at, *([d.progress_at] if d.progress_at else [])]
            + [t.started_at for t in latest if t.started_at is not None]
        )
        started = any(t.has_started for t in latest)
        cfg = s.config.download
        threshold, limit = (
            ("stall_after", cfg.stall_after_s)
            if started
            else ("queue_stall_after", cfg.queue_stall_after_s)
        )
        idle = (now - since).total_seconds()
        return Stall(threshold, idle) if idle >= limit else None

    # --- Failures, step 2: fallback to a new Candidate, then 3: Unavailable ---------

    async def _fall_back(
        self, s: Services, d: Download, folder: Path, failures: tuple[FileFailure, ...]
    ) -> DownloadReport:
        """Fall back from failed `d` to a new Candidate, once even when overlapping checks
        both find it failed: offer the fallback shortlist, queue the top Candidate under
        auto_download, or mark the Release Unavailable."""
        async with self._falling_back:
            if (done := self._settled_report(s, d.id)) is not None:
                return done
            current = s.store.download(d.id)
            if current is None:  # cancelled meanwhile
                return _settled(d, folder, "failed", failures=failures)
            offer = self._live_fallback(s, current)
            if offer is None:
                auto = current.auto_download or s.config.auto_download
                result = await self._fallback_search(s, current, auto)
            else:
                result = offer
            report = _fallback_report(current, folder, failures, result)
            if s.store.download(d.id) is None:  # replaced or Unavailable: reported once
                self._remember_settled(s, d.id, report)
            return report

    def _live_fallback(self, s: Services, d: Download) -> NeedsChoice | None:
        """The fallback shortlist offered for `d`, unless its choices were withdrawn."""
        self._drop_expired(s)
        offer = self._fallbacks.get(d.id)
        if not d.awaiting_fallback or offer is None:
            return None
        if any(c.choice_id not in self._choices for c in offer.choices):
            return None
        return offer

    async def _fallback_search(self, s: Services, d: Download, auto: bool) -> ItemResult:
        """A fresh search for `d`'s Release (the edition it was queued as), leaving out every
        uploader that failed for it. A shortlist keeps `d` awaiting its choice."""
        tried = _Tried(
            excluded=(*d.excluded_uploaders, d.candidate.username)
            if d.candidate.username not in d.excluded_uploaders
            else d.excluded_uploaders,
            failed=d.attempts,
            replaces=d.id,
        )
        group = ReleaseGroup(
            d.release.release_group_id,
            d.release.release_group_title or d.release.title,
            d.release.artist,
            (d.release,),
        )
        search = _Search(
            group,
            d.release,
            d.track,
            auto,
            exact_edition=True,
            tried=tried,
            allow_duplicate=d.allow_duplicate,
            pinned_edition=d.pinned_edition,
        )
        genre = GenreFit(Decided(d.genres, None))
        result: ItemResult | None = None
        out_of_fallbacks = 0 < tried.failed >= s.config.download.max_fallbacks
        cached = self._shortlists.get(d.id)
        if (
            not out_of_fallbacks
            and cached is not None
            and s.clock.monotonic() - cached.created_at < CHOICE_TTL
        ):
            usable = tuple(c for c in cached.candidates if c.username not in tried.excluded)
            if usable:
                result = await self._deliver_candidates(
                    s, search, genre, usable, created_at=cached.created_at
                )
        if result is None:
            result = await self._find_on_soulseek(s, search, genre)
        if isinstance(result, NeedsChoice):
            s.store.save_download(replace(d, awaiting_fallback=True))
            self._fallbacks[d.id] = result
        return result

    # --- manage_download -----------------------------------------------------------

    async def manage_download(
        self, download_id: str, action: ManageAction
    ) -> ManageDownloadOutcome:
        """`cancel`: cancel the transfers, delete the Staging folder and the record. `switch`:
        cancel the transfers, then fall back to a new Candidate, always offered as a
        shortlist; the folder and record go once one is queued. For a `duplicate` Download,
        `discard` deletes the staged folder and the record, and `file_anyway` files it
        beside the existing copy."""
        s = self._services()
        async with self._download_lock(download_id):
            return await self._manage_download_unlocked(s, download_id, action)

    async def _manage_download_unlocked(
        self, s: Services, download_id: str, action: ManageAction
    ) -> ManageDownloadOutcome:
        d = s.store.download(download_id)
        if d is None:
            raise NotFound(f"no Download with ID {download_id}")
        if action in ("discard", "file_anyway"):
            if not d.duplicate_of:
                raise InvalidArguments(
                    f"only a duplicate Download can be discarded or filed anyway; {download_id} "
                    "isn't one (cancel it instead)"
                )
            if action == "discard":
                deleted, leftover = self._drop_download(s, d.id)
                return Discarded(d.id, deleted, leftover=leftover)
            anyway = replace(d, allow_duplicate=True, duplicate_of=())
            s.store.save_download(anyway)
            return await self._file(s, anyway, s.config.staging / d.staging_subfolder)
        if action == "switch" and d.duplicate_of:
            raise InvalidArguments(
                "a duplicate Download is complete: discard it, or file it anyway"
            )
        if action == "switch" and d.missing_flag_id is not None:
            raise InvalidArguments(
                "a missing-release override download has no Release to rank another folder "
                "by: it can only be cancelled"
            )
        await self._cancel_transfers(s, d)
        if action == "cancel":
            deleted, leftover = self._drop_download(s, d.id)
            return Cancelled(d.id, deleted, leftover=leftover)
        async with self._falling_back:
            current = s.store.download(d.id)
            if current is None:
                raise NotFound(f"no Download with ID {download_id}")
            if (offer := self._live_fallback(s, current)) is not None:
                return offer
            result = await self._fallback_search(s, current, auto=False)
        assert isinstance(result, NeedsChoice | UnavailableItem)
        return result

    async def _cancel_transfers(self, s: Services, d: Download) -> None:
        latest = await s.slskd.batch_status(d.batch_id) or []
        for t in latest:
            if not t.is_completed:
                await s.slskd.cancel(d.candidate.username, t.transfer_id)

    def _drop_download(self, s: Services, download_id: str) -> tuple[Path | None, Path | None]:
        """Delete a Download's record and, if no other active Download or Flag shares its
        Staging folder, best-effort remove that folder and prune empty ancestors. Returns
        `(deleted, leftover)`."""
        d = s.store.download(download_id)
        if d is None:
            self._fallbacks.pop(download_id, None)
            self._shortlists.pop(download_id, None)
            return None, None
        self._fallbacks.pop(download_id, None)
        self._shortlists.pop(download_id, None)
        self._staging_rechecked.discard(d.batch_id)
        s.store.delete_download(download_id)
        if s.store.staging_subfolder_in_use(d.staging_subfolder):
            return None, None
        return _remove_staging_dir(
            s.config.staging / d.staging_subfolder, staging_root=s.config.staging
        )

    # --- Failures, step 1: retry from the same Candidate -------------------------

    async def _retry(
        self, s: Services, d: Download, latest: Sequence[TransferStatus]
    ) -> _Requeued | _UploaderUnreachable:
        """Re-queue the failed files of `d`'s latest batch, keeping the ones that arrived.

        The retry is used up either way. Overlapping checks retry it once: the later one
        shares the outcome of the first.
        """
        async with self._retrying:
            followed = s.store.download(d.id)
            # The same batch and retry count: no other check has retried or used it up yet.
            # Compared field by field, since `followed` was read back from state.db.
            if followed is not None and (followed.batch_id, followed.retries) == (
                d.batch_id,
                d.retries,
            ):
                return await self._requeue_failed(s, d, latest)
            if followed is not None and followed.batch_id != d.batch_id:
                return _Requeued(followed)
            return _UploaderUnreachable()

    async def _requeue_failed(
        self, s: Services, d: Download, latest: Sequence[TransferStatus]
    ) -> _Requeued | _UploaderUnreachable:
        """slskd has no retry endpoint, so the same filenames and sizes are posted again as a
        new batch into the same folder."""
        failed = {t.filename for t in latest if not t.is_succeeded}
        files = [f for f in d.candidate.files if f.filename in failed]
        batch = await _queue_files(s, d.candidate, files, d.staging_subfolder)
        if isinstance(batch, QueueFailed):
            s.store.save_download(replace(d, retries=d.retries + 1))
            return _UploaderUnreachable()
        requeued = replace(
            d,
            batch_id=batch.batch_id,
            enqueue_failures=batch.failures,
            retries=d.retries + 1,
            arrived=(*d.arrived, *(t for t in latest if t.is_succeeded)),
            # A stall is measured afresh for the new batch.
            progress_bytes=0,
            progress_at=s.clock.now(),
        )
        s.store.save_download(requeued)
        return _Requeued(requeued)

    # --- Tag and file --------------------------------------------------------------

    async def _file(self, s: Services, d: Download, folder: Path) -> DownloadReport:
        """File `d` once, even when overlapping `check_downloads` calls both find it settled.

        beets files one Release at a time anyway; holding the lock across the whole step means
        a second caller sees the first one's outcome instead of an emptied Staging folder.
        """
        async with self._filing:
            if (done := self._settled_report(s, d.id)) is not None:
                return done
            report = await self._file_unlocked(s, d, folder)
            if s.store.download(d.id) is None:
                self._remember_settled(s, d.id, report)
            return report

    async def _file_unlocked(self, s: Services, d: Download, folder: Path) -> DownloadReport:
        current = s.store.download(d.id)
        if current is not None and current.duplicate_of:  # held by an overlapping check
            return _duplicate_report(current, folder)
        try:
            release, track, adopted_from = await _adopt_release(
                s, folder, d.release, d.track, pinned_edition=d.pinned_edition
            )
        except ServiceUnavailable as e:
            failed = FilingFailed(
                f"MusicBrainz could not be reached to look up embedded Release ID: {e}"
            )
            return self._filing_failed(s, d, folder, failed)
        if not d.pinned_edition and d.candidate.release.id and release.id != d.candidate.release.id:
            adopted_from = d.candidate.release
        reported = replace(d, release=release, track=track) if adopted_from is not None else d
        if not d.allow_duplicate:
            # The duplicate check again: the Release may have been filed or tagged since it was
            # queued (or adopted from embedded tags).
            try:
                found = await in_library(s.library_index, release, track=track)
            except (ServiceUnavailable, AuthRejected) as e:
                failed = FilingFailed(f"the Library index could not be checked for duplicates: {e}")
                return self._filing_failed(s, reported, folder, failed)
            found += await in_ready(s.config.ready, release, track=track)
            same = tuple(x for x in found if x.kind == "same-release")
            if same:
                return _hold_duplicate(s, reported, folder, same)
        if release.id == d.release.id:
            release, track = await _enrich_release(s, release, track)
        release_genres = fresh_genres(s, release, d.genres)
        reported_genres = (
            track_genres(track, release_genres) if track is not None else release_genres
        )
        if reported_genres != reported.genres:
            reported = replace(reported, genres=reported_genres)
        _staging_dir_exists(folder)
        report: DownloadReport | None = None
        with anyio.CancelScope(shield=True):
            try:
                outcome = await s.filer.file(
                    ToFile(
                        release=release,
                        folder=folder,
                        genres=release_genres,
                        track_genres=recording_genres_map(release),
                        track=track,
                    )
                )
            except FilingFailed as e:
                if not e.leftovers:
                    report = self._filing_failed(s, reported, folder, e)
                else:
                    # Filing again would collide with the leftovers, so the Download is reported
                    # once, like a weak match; its files are still in Staging.
                    s.store.delete_download(d.id)
                    stuck = ", ".join(str(p) for p in e.leftovers)
                    report = _settled(
                        reported,
                        folder,
                        "filing_failed",
                        detail=f"{e}. Not tried again: the undo left {stuck} in the Ready folder; "
                        "remove them by hand, then re-request the Release",
                    )
            else:
                # Its record is deleted once filed, or once held as a weak match: the Flag follows
                # the staged folder from then on, and the Download is reported once.
                match outcome:
                    case WeakMatch():
                        fallback = await _try_release_group_fallback(
                            s,
                            folder,
                            release,
                            release_genres,
                            pinned_edition=d.pinned_edition,
                            already_adopted=adopted_from is not None,
                            track=track,
                            allow_duplicate=d.allow_duplicate,
                        )
                        match fallback:
                            case _FallbackDuplicate(release=fb_release, duplicates=dupes):
                                report = _hold_duplicate(
                                    s, replace(reported, release=fb_release), folder, dupes
                                )
                            case _FallbackFiled(release=fb_release, filed=filed):
                                s.store.delete_download(d.id)
                                fb_reported = replace(reported, release=fb_release)
                                notes, thin = await _filed_effects(
                                    s, d.staging_subfolder, fb_release, release, filed
                                )
                                report = _settled(
                                    fb_reported,
                                    folder,
                                    "filed",
                                    library_paths=filed.paths,
                                    notes=notes,
                                    thin_genre=thin,
                                )
                            case None:
                                s.store.delete_download(d.id)
                                report = _hold_staged(
                                    s,
                                    reported,
                                    folder,
                                    "weak-match",
                                    outcome.reason,
                                    outcome.reason,
                                )
                    case Filed():
                        s.store.delete_download(d.id)
                        notes, thin = await _filed_effects(
                            s, d.staging_subfolder, release, adopted_from, outcome
                        )
                        report = _settled(
                            reported,
                            folder,
                            "filed",
                            library_paths=outcome.paths,
                            notes=notes,
                            thin_genre=thin,
                        )
            if s.store.download(d.id) is None:
                self._remember_settled(s, d.id, report)
        assert report is not None
        return report

    def _filing_failed(
        self, s: Services, d: Download, folder: Path, e: FilingFailed
    ) -> DownloadReport:
        """Count a failed filing. It is tried again on the next check, until FILING_ATTEMPTS
        in a row have failed: then the Download is no longer followed, and its folder is held
        in Staging under a blocking filing-failed Flag. Reported once."""
        attempts = d.filing_attempts + 1
        if s.store.download(d.id) is None:  # cancelled meanwhile: nothing to count or hold
            return _settled(d, folder, "filing_failed", detail=str(e))
        if attempts < FILING_ATTEMPTS:
            s.store.save_download(replace(d, filing_attempts=attempts))
            return _settled(d, folder, "filing_failed", detail=str(e))
        s.store.delete_download(d.id)
        detail = (
            f"{e}. Failed {attempts} times in a row, so it is no longer tried automatically: "
            "the files stay in the Staging folder. Fix the cause, then retry the Flag"
        )
        return _hold_staged(s, d, folder, "filing-failed", str(e), detail)

    async def _missing_from_staging(
        self,
        s: Services,
        folder: Path,
        transfers: Sequence[TransferStatus],
        *,
        recheck: bool,
    ) -> list[FileFailure]:
        """The Succeeded `transfers` whose file isn't in `folder`, with slskd's `exception`
        (such as "Access to the path … is denied.") as part of the reason."""
        names = [remote_basename(t.filename) for t in transfers]
        missing = _missing(folder, names)
        if recheck:
            for delay in STAGING_RECHECKS:
                if not missing:
                    break
                await s.clock.sleep(delay)
                missing = _missing(folder, names)
        reason = "slskd reports it done, but it's not in the Staging folder"
        failures: list[FileFailure] = []
        for name in missing:
            # Matched per transfer: two discs can share a basename and fail differently.
            exceptions = [
                t.exception
                for t in transfers
                if t.exception and remote_basename(t.filename) == name
            ]
            failures += [FileFailure(name, f"{reason}: {e}") for e in exceptions] or [
                FileFailure(name, reason)
            ]
        return failures

    # --- list_pending and manage_pending --------------------------------------------

    def pending_counts(self) -> tuple[int, int]:
        """How many Flags and Unavailables are waiting: the line every tool response ends
        with."""
        return self._services().store.pending_counts()

    def list_pending(
        self,
        kind: PendingKind | None = None,
        text: str | None = None,
        older_than: datetime | None = None,
    ) -> Pending:
        """Flags, Unavailables and genre overrides matching every filter given, with counts
        per kind of everything waiting. `text` matches what an entry is about, ignoring case;
        `older_than` keeps entries first raised or seen before it."""
        store = self._services().store
        flags, unavailables = store.flags(), store.unavailables()
        overrides = store.genre_overrides()
        counts: dict[PendingKind, int] = dict.fromkeys(PENDING_KINDS, 0)
        for f in flags:
            counts[f.kind] += 1
        counts["unavailable"] = len(unavailables)
        counts["genre-override"] = len(overrides)

        def keep(entry_kind: PendingKind, about: str, since: datetime) -> bool:
            return (
                (kind is None or kind == entry_kind)
                and (text is None or text.casefold() in about.casefold())
                and (older_than is None or since < older_than)
            )

        return Pending(
            flags=tuple(f for f in flags if keep(f.kind, _flag_about(f), f.raised_at)),
            unavailables=tuple(u for u in unavailables if keep(u.kind, u.name, u.first_seen)),
            genre_overrides=tuple(
                o for o in overrides if keep("genre-override", o.name, o.saved_at)
            ),
            counts=counts,
        )

    async def manage_pending(
        self,
        action: PendingAction,
        *,
        ids: Sequence[str] | None = None,
        kind: PendingKind | None = None,
        every: bool = False,
        last_tried_before: datetime | None = None,
        mbid: str | None = None,
        delete_files: bool = False,
        url: str | None = None,
    ) -> list[tuple[str, PendingOutcome]]:
        """Retry or dismiss the Flags and Unavailables named by `ids`, by `kind`, or `every`
        one; accept the genres of the Release groups of thin-genre Flags with a genre override
        (`override_genre`), or remove overrides named by Release group ID (`remove_override`);
        save a web link found for a missing-release Flag (`set_elsewhere_url`, with `url`); or
        search Soulseek unchecked for a missing-release Flag (`download_override`).

        A retry is only ever made on request. `last_tried_before` keeps entries not tried
        since; `mbid` pins a retry of one entry to a MusicBrainz Release. Returns one outcome
        per entry, by its ID."""
        s = self._services()
        if action == "set_elsewhere_url":
            if kind is not None or every:
                raise InvalidArguments("set_elsewhere_url takes one Flag ID as ids")
            return list(set_elsewhere_url(s, ids, url))
        if action == "download_override":
            if kind is not None or every:
                raise InvalidArguments("download_override takes one Flag ID as ids")
            return [await self._download_override(s, ids)]
        if action == "remove_override":
            return remove_overrides(s, ids, kind, every)
        if action == "override_genre":
            return await override_genres(s, ids, kind, every)
        targets = _targets(s, ids, kind, every)
        if last_tried_before is not None:
            targets = [t for t in targets if t.tried_at < last_tried_before]
        if mbid is not None and len(targets) != 1:
            raise InvalidArguments("an mbid pins the retry of one entry: name exactly one ID")
        outcomes: list[tuple[str, PendingOutcome]] = []
        for target in targets:
            if action == "dismiss":
                outcomes.append((target.id, self._dismiss(s, target, delete_files)))
                continue
            try:
                outcome = await self._retry_entry(s, target, mbid)
            except (ServiceUnavailable, AuthRejected) as e:
                outcome = ItemError(target.name, e.service, str(e))
            outcomes.append((target.id, outcome))
        return outcomes

    async def _download_override(
        self, s: Services, ids: Sequence[str] | None
    ) -> tuple[str, PendingOutcome]:
        if ids is None or len(ids) != 1:
            raise InvalidArguments("download_override takes one missing-release Flag ID as ids")
        [flag_id] = ids
        flag = s.store.flag(flag_id)
        if flag is None:
            raise NotFound(f"no Flag {flag_id}")
        if flag.kind != "missing-release":
            raise InvalidArguments(
                f"only a missing-release Flag can use download_override, not {flag_id}"
            )
        if flag.staging_subfolder is not None:
            raise InvalidArguments(f"{flag_id} already has an override download staged")
        try:
            outcome: PendingOutcome = await self._offer_override(s, flag)
        except (ServiceUnavailable, AuthRejected) as e:
            outcome = ItemError(flag.subject, e.service, str(e))
        return flag_id, outcome

    def _dismiss(self, s: Services, target: Flag | Unavailable, delete_files: bool) -> Dismissed:
        if isinstance(target, Unavailable):
            s.store.delete_unavailable(target.id)
            return Dismissed(target.id)
        s.store.delete_flag(target.id)
        if (
            delete_files
            and target.blocking
            and target.staging_subfolder
            and not s.store.staging_subfolder_in_use(target.staging_subfolder)
        ):
            deleted, leftover = _remove_staging_dir(
                s.config.staging / target.staging_subfolder, staging_root=s.config.staging
            )
        else:
            deleted, leftover = None, None
        return Dismissed(target.id, deleted=deleted, leftover=leftover)

    async def _retry_entry(
        self, s: Services, target: Flag | Unavailable, mbid: str | None
    ) -> PendingOutcome:
        if isinstance(target, Unavailable):
            # Searched and ranked again through the normal Candidate choice, or queued under
            # auto_download; still unavailable counts another attempt.
            release = target.release
            releases = await s.musicbrainz.release_group_releases(release.release_group_id)
            editions = (
                releases if any(r.id == release.id for r in releases) else (release, *releases)
            )
            group = ReleaseGroup(
                release.release_group_id,
                release.release_group_title or release.title,
                release.artist,
                editions,
            )
            genre = await decide_genre(s, release)
            auto = s.config.auto_download
            search = _Search(group, release, target.track, auto, exact_edition=False)
            return await self._unless_duplicate(s, search, genre)
        outcome = await self._retry_flag(s, target, mbid)
        if (still := s.store.flag(target.id)) is not None:
            s.store.save_flag(replace(still, last_tried=s.clock.now(), attempts=still.attempts + 1))
        return outcome

    async def _retry_flag(self, s: Services, flag: Flag, mbid: str | None) -> PendingOutcome:
        match flag.kind:
            case "weak-match" | "filing-failed":
                release, track = flag.release, flag.track
                pinned_edition = flag.pinned_edition or mbid is not None
                if mbid is not None:
                    pinned = await self._pinned(s, mbid)
                    if isinstance(pinned, NotFoundItem):
                        return pinned
                    release = pinned
                    if track is not None:
                        track = track_on(release, {track.recording_id}, track.title)
                if release is None or flag.staging_subfolder is None:
                    return NotFoundItem(flag.subject, "this Flag has no staged Release to file")
                genre = Decided(flag.genres, None)
                return await self._file_staged(
                    s,
                    flag,
                    release,
                    track,
                    genre,
                    pinned_edition=pinned_edition,
                    adopt=not pinned_edition,
                    explicit_pin=mbid is not None,
                )
            case "missing-release" if flag.staging_subfolder is not None:
                # An override download is staged: import it once MusicBrainz has the Release,
                # found again from the original request, or pinned by the mbid.
                resolved = await (
                    self._resolve_request(s, flag)
                    if mbid is None
                    else self._pin_request(s, flag, mbid)
                )
                if isinstance(resolved, NotFoundItem | Flagged):
                    return resolved
                # Nothing was decided for an override download: decide the genre now.
                release, track = resolved
                return await self._file_deciding_genre(
                    s, flag, release, track, pinned_edition=mbid is not None
                )
            case "missing-release":
                item = RequestItem(mbid=mbid) if mbid is not None else _request_item(flag)
                result = await self._request_one(s, item, s.config.auto_download)
                if not isinstance(result, Flagged | NotFoundItem | ItemError):
                    # Resolved in MusicBrainz: the normal request flow takes over.
                    s.store.delete_flag(flag.id)
                return result
            case "thin-genre":
                return await retry_thin_genre(s, flag)

    async def _resolve_request(
        self, s: Services, flag: Flag
    ) -> tuple[Release, Track | None] | Flagged:
        """The Release (and single Track) a missing-release Flag's original request names, now
        that MusicBrainz may have it; else the Flag, still standing."""
        item = _request_item(flag)
        terms = item.terms
        find = find_track if terms.track else find_release_groups
        found = await find(s.musicbrainz, Wanted(item.describe(), terms))
        if not found.groups:
            reason = (
                "MusicBrainz still has no official Release matching this, after "
                f"{_listed(found.tried)}"
            )
        elif len(found.groups) > 1 or found.close:
            reason = "MusicBrainz has several Release groups that could be this"
        elif target := await soulseek_target(
            s.musicbrainz,
            found.groups[0],
            found.wanted,
            preferred_countries=s.config.musicbrainz.preferred_countries,
        ):
            return target.release, target.track
        else:
            reason = f"MusicBrainz lists no Release of {found.groups[0].title} to file it by"
        return Flagged(flag.subject, reason, STAGED_MISSING_HINT, flag.id)

    async def _pin_request(
        self, s: Services, flag: Flag, mbid: str
    ) -> tuple[Release, Track | None] | NotFoundItem:
        """The Release `mbid` names, and on it the single Track the Flag's request asked for."""
        pinned = await self._pinned(s, mbid)
        if isinstance(pinned, NotFoundItem):
            return pinned
        title = flag.request.track if flag.request else None
        if not title:
            return pinned, None
        track = track_on(pinned, (), title)
        if track is None:
            return NotFoundItem(mbid, f"this Release has no Track named {title!r}")
        return pinned, track

    async def _pinned(self, s: Services, mbid: str) -> Release | NotFoundItem:
        release_id = _parse_release_id(mbid)
        if release_id is None:
            return NotFoundItem(mbid, "not a MusicBrainz Release ID or release URL")
        release = await s.musicbrainz.lookup_release(release_id)
        return release or NotFoundItem(mbid, "MusicBrainz has no Release with this ID")

    async def _file_deciding_genre(
        self,
        s: Services,
        flag: Flag,
        release: Release,
        track: Track | None,
        *,
        pinned_edition: bool = False,
    ) -> FiledItem | FilingFailedItem | Flagged:
        """Decide the specific genres of a staged folder filed with none (an override download)."""
        genre = await decide_genre(s, release, flag.genres)
        if genre.thin is not None:
            raise_thin_genre(s, release, genre.thin)
        return await self._file_staged(
            s, flag, release, track, genre.decided, pinned_edition=pinned_edition, adopt=False
        )

    async def _file_staged(
        self,
        s: Services,
        flag: Flag,
        release: Release,
        track: Track | None,
        genre: Decided,
        *,
        pinned_edition: bool = False,
        adopt: bool = False,
        explicit_pin: bool = False,
    ) -> FiledItem | FilingFailedItem | Flagged:
        """Import a Flag's staged folder as `release`, under `genre`. Filing clears its
        blocking Flags; a weak match leaves (or turns it into) a weak-match Flag on the
        folder, which keeps the genres."""
        assert flag.staging_subfolder is not None
        folder = s.config.staging / flag.staging_subfolder
        adopted_from: Release | None = None
        if adopt:
            release, track, adopted_from = await _adopt_release(
                s, folder, release, track, pinned_edition=pinned_edition
            )
        existing = [
            d
            for d in await in_ready(s.config.ready, release, track=track)
            if d.kind == "same-release"
        ]
        if existing:
            where = ", ".join(d.path or d.title for d in existing)
            reason = f"{release.display_name} is already in the Ready folder, at {where}"
            saved_flag = replace(
                flag,
                reason=reason,
                **(
                    {"release": release, "track": track, "pinned_edition": pinned_edition}
                    if explicit_pin
                    else {}
                ),
            )
            s.store.save_flag(saved_flag)
            return Flagged(flag.subject, reason, ALREADY_FILED_HINT, flag.id, flag.kind)
        async with self._filing:
            enriched_release, enriched_track = (
                (release, track)
                if adopted_from is not None
                else await _enrich_release(s, release, track)
            )
            _staging_dir_exists(folder)
            try:
                outcome = await s.filer.file(
                    ToFile(
                        release=enriched_release,
                        folder=folder,
                        genres=genre.genres,
                        track_genres=recording_genres_map(enriched_release),
                        track=enriched_track,
                    )
                )
            except FilingFailed as e:
                if e.leftovers:
                    # Filing again would collide with the leftovers, as in check_downloads: the
                    # Flag is dropped so it isn't retried, and its files stay in Staging.
                    s.store.delete_flag(flag.id)
                    stuck = ", ".join(str(p) for p in e.leftovers)
                    return FilingFailedItem(
                        flag.subject,
                        f"{e}. Not tried again: the undo left {stuck} in the Ready folder; remove "
                        "them by hand, then re-request the Release",
                        e.leftovers,
                    )
                if flag.kind != "filing-failed":
                    return Flagged(
                        flag.subject, f"filing failed: {e}", RETRY_HINT, flag.id, flag.kind
                    )
                saved_flag = replace(
                    flag,
                    reason=str(e),
                    **(
                        {"release": release, "track": track, "pinned_edition": pinned_edition}
                        if explicit_pin
                        else {}
                    ),
                )
                s.store.save_flag(saved_flag)
                return Flagged(flag.subject, str(e), FILING_RETRY_HINT, flag.id, flag.kind)
        match outcome:
            case Filed():
                s.store.delete_flag(flag.id)
                notes, thin = await _filed_effects(
                    s, flag.staging_subfolder, enriched_release, adopted_from, outcome
                )
                return FiledItem(release, outcome.paths, notes, thin)
            case WeakMatch():
                if flag.kind != "weak-match":
                    s.store.delete_flag(flag.id)
                weak = s.store.raise_flag(
                    replace(
                        flag,
                        id=new_id("fl") if flag.kind != "weak-match" else flag.id,
                        kind="weak-match",
                        reason=outcome.reason,
                        release=release,
                        track=track,
                        request=None,
                        genres=genre.genres,
                        pinned_edition=pinned_edition,
                    )
                )
                return Flagged(flag.subject, outcome.reason, RETRY_HINT, weak.id, "weak-match")


async def _adopt_release(
    s: Services,
    folder: Path,
    release: Release,
    track: Track | None,
    *,
    pinned_edition: bool,
) -> tuple[Release, Track | None, Release | None]:
    """Adopt an official same-group Release named by every staged audio file's `mb_albumid`.

    Returns `(release, track, original)` where `original` is set only when adopted.
    """
    if pinned_edition or not release.id or not _staging_dir_exists(folder):
        return release, track, None
    embedded = await embedded_release_id(folder)
    if embedded is None or embedded.casefold() == release.id.casefold():
        return release, track, None
    adopted = await s.musicbrainz.lookup_release(embedded)
    if adopted is None:
        return release, track, None
    if (
        adopted.release_group_id != release.release_group_id
        or (adopted.status or "").casefold() != "official"
    ):
        return release, track, None
    preferred = s.config.musicbrainz.preferred_countries
    if release_preference_key(adopted, preferred) > release_preference_key(release, preferred):
        return release, track, None
    if track is not None:
        ids = {track.recording_id} if track.recording_id else ()
        adopted_track = track_on(adopted, ids, track.title)
        if adopted_track is None:
            return release, track, None
        return adopted, adopted_track, release
    return adopted, None, release


EDITION_FALLBACK_LIMIT = 5


def _duration_fit_score(release: Release, staged_durations: Sequence[float]) -> float:
    """Lower is a better tracklist/duration fit between staged audio files and `release`."""
    score = 0.0
    for actual_s, track in zip(staged_durations, release.tracks, strict=True):
        if track.length_ms and track.length_ms > 0:
            score += abs(actual_s - track.length_ms / 1000.0)
        else:
            score += 10.0
    return score


@dataclass(frozen=True)
class _FallbackFiled:
    release: Release
    filed: Filed


@dataclass(frozen=True)
class _FallbackDuplicate:
    release: Release
    duplicates: tuple[Duplicate, ...]


async def _try_release_group_fallback(
    s: Services,
    folder: Path,
    release: Release,
    genres: tuple[str, ...],
    *,
    pinned_edition: bool,
    already_adopted: bool,
    track: Track | None,
    allow_duplicate: bool,
) -> _FallbackFiled | _FallbackDuplicate | None:
    """When an unpinned full-Release Download fails as `weak-match` without embedded `mb_albumid`
    adoption, try up to 5 other official Releases in the same Release group with matching track
    count, ordered by best tracklist/duration fit."""
    if pinned_edition or already_adopted or track is not None or not release.release_group_id:
        return None
    staged_durations = await staged_audio_durations(folder)
    if not staged_durations:
        return None
    try:
        all_editions = await s.musicbrainz.release_group_releases(release.release_group_id)
    except ServiceUnavailable:
        return None
    editions = [
        r
        for r in all_editions
        if r.id != release.id
        and (r.status or "").casefold() == "official"
        and len(r.tracks) == len(staged_durations)
    ]
    preferred = s.config.musicbrainz.preferred_countries
    editions.sort(
        key=lambda r: (
            _duration_fit_score(r, staged_durations),
            release_preference_key(r, preferred),
        )
    )
    for edition in editions[:EDITION_FALLBACK_LIMIT]:
        if not allow_duplicate:
            try:
                found = await in_library(s.library_index, edition)
            except (ServiceUnavailable, AuthRejected):
                continue
            found += await in_ready(s.config.ready, edition)
            same = tuple(x for x in found if x.kind == "same-release")
            if same:
                return _FallbackDuplicate(edition, same)
        enriched, _ = await _enrich_release(s, edition, None)
        try:
            outcome = await s.filer.file(
                ToFile(
                    release=enriched,
                    folder=folder,
                    genres=genres,
                    track_genres=recording_genres_map(enriched),
                    track=None,
                )
            )
        except FilingFailed:
            continue
        if isinstance(outcome, Filed):
            return _FallbackFiled(enriched, outcome)
    return None


async def _enrich_release(
    s: Services, release: Release, track: Track | None
) -> tuple[Release, Track | None]:
    """Fetch full MusicBrainz metadata for `release` right before tagging, falling back to the
    stored `release` when MusicBrainz cannot be reached or no longer has it."""
    if not release.id:
        return release, track
    try:
        rich = await s.musicbrainz.lookup_release(
            release.id, retries=False, request_timeout=ENRICH_TIMEOUT
        )
    except ServiceUnavailable:
        return release, track
    if rich is None:
        return release, track
    if track is None:
        return rich, None
    rich_track = track_on(rich, {track.recording_id}, track.title)
    if rich_track is None:
        return release, track
    return rich, rich_track


def _targets(
    s: Services, ids: Sequence[str] | None, kind: PendingKind | None, every: bool
) -> list[Flag | Unavailable]:
    if sum((ids is not None, kind is not None, every)) != 1:
        raise InvalidArguments("name the entries by exactly one of ids, kind or all")
    if kind == "genre-override":
        raise InvalidArguments("genre overrides are removed with remove_override, not retried")
    entries: list[Flag | Unavailable] = [*s.store.flags(), *s.store.unavailables()]
    if ids is None:
        return [e for e in entries if every or kind == e.kind]
    by_id = {e.id: e for e in entries}
    unknown = [i for i in ids if i not in by_id]
    if unknown:
        raise NotFound(f"no Flag or Unavailable with ID {', '.join(unknown)}")
    return [by_id[i] for i in dict.fromkeys(ids)]


def _request_item(flag: Flag) -> RequestItem:
    """A missing-release Flag's original request, to resolve again."""
    terms = flag.request or SearchTerms()
    return RequestItem(
        artist=terms.artist,
        release=terms.release,
        track=terms.track,
        query=terms.query,
        genres=flag.genres,
    )


def _flag_about(f: Flag) -> str:
    about = [f.subject]
    if f.release is not None:
        about.append(f.release.display_name)
    if f.request is not None:
        about += [t for t in (f.request.artist, f.request.release, f.request.track) if t]
    return " ".join(about)


async def _queue_files(
    s: Services, candidate: Candidate, files: Sequence[SharedFile], subfolder: str
) -> QueuedBatch | QueueFailed:
    """Queue `files` from `candidate`'s uploader into the Staging subfolder `subfolder`."""
    try:
        return await s.slskd.queue_batch(
            candidate.username,
            files,
            destination=f"{s.config.paths.staging_subdir}/{subfolder}",
            external_id=candidate.release.id,
        )
    except NotFound as e:
        return QueueFailed(str(e), uploader_offline=True)


def _hold_staged(
    s: Services, d: Download, folder: Path, kind: FlagKind, reason: str, detail: str
) -> DownloadReport:
    """Hold `d`'s staged folder under a blocking Flag of `kind`, and report it `flagged`."""
    flag = s.store.raise_flag(
        Flag(
            id=new_id("fl"),
            kind=kind,
            subject=d.staging_subfolder,
            reason=reason,
            raised_at=s.clock.now(),
            release=d.release,
            track=d.track,
            staging_subfolder=d.staging_subfolder,
            genres=d.genres,
            pinned_edition=d.pinned_edition,
        )
    )
    return _flagged_report(d, folder, kind, flag.id, detail)


def _hold_duplicate(
    s: Services, d: Download, folder: Path, existing: tuple[Duplicate, ...]
) -> DownloadReport:
    """Hold `d` in Staging as a duplicate of `existing`, until the user discards it or files
    it anyway."""
    held = replace(d, duplicate_of=existing)
    if s.store.download(d.id) is not None:  # not cancelled meanwhile
        s.store.save_download(held)
    return _duplicate_report(held, folder)


def _duplicate_report(d: Download, folder: Path) -> DownloadReport:
    return _settled(
        d, folder, "duplicate", duplicates=d.duplicate_of, actions=("discard", "file_anyway")
    )


def _flagged_report(
    d: Download, folder: Path, kind: FlagKind, flag_id: str, detail: str
) -> DownloadReport:
    return _settled(d, folder, "flagged", flag=kind, flag_id=flag_id, detail=detail)


def _actions(d: Download) -> tuple[DownloadAction, ...]:
    """What can be done about a Download still underway."""
    return ("cancel",) if d.missing_flag_id is not None else ("cancel", "switch")


def _fallback_report(
    d: Download, folder: Path, failures: tuple[FileFailure, ...], result: ItemResult
) -> DownloadReport:
    """Report failed `d` by what its fallback came to."""
    match result:
        case NeedsChoice():
            return _settled(
                d,
                folder,
                "awaiting_fallback",
                failures=failures,
                fallback=result,
                actions=("cancel",),
            )
        case Queued(download=queued, leftover=leftover):
            return DownloadReport(
                queued,
                "in_progress",
                percent=0.0,
                speed=0.0,
                path=folder.parent / queued.staging_subfolder,
                notes=_staging_leftover_notes(leftover),
                failures=failures,
                replaces=d.id,
                actions=_actions(queued),
            )
        case UnavailableItem():
            return _settled(
                d,
                folder,
                "unavailable",
                failures=failures,
                unavailable=result,
                notes=_staging_leftover_notes(result.leftover),
            )
        case _:
            # A fallback for a single Track whose new folder lacks it; nothing else is
            # reachable from a fallback search.
            return _settled(d, folder, "failed", failures=failures, actions=("cancel",))


def _settled(
    d: Download,
    folder: Path,
    state: DownloadState,
    *,
    failures: tuple[FileFailure, ...] = (),
    fallback: NeedsChoice | None = None,
    unavailable: UnavailableItem | None = None,
    actions: tuple[DownloadAction, ...] = (),
    library_paths: tuple[Path, ...] = (),
    notes: tuple[FilingNote, ...] = (),
    flag: FlagKind | None = None,
    flag_id: str | None = None,
    detail: str | None = None,
    thin_genre: ThinGenre | None = None,
    duplicates: tuple[Duplicate, ...] = (),
) -> DownloadReport:
    """A report for a Download whose transfers are all done."""
    return DownloadReport(
        d,
        state,
        percent=100.0,
        speed=0.0,
        path=folder,
        library_paths=library_paths,
        notes=notes,
        flag=flag,
        flag_id=flag_id,
        detail=detail,
        thin_genre=thin_genre,
        failures=failures,
        fallback=fallback,
        unavailable=unavailable,
        duplicates=duplicates,
        actions=actions,
    )


def _staging_dir_exists(folder: Path) -> bool:
    """Whether `folder` exists as a directory, revalidating its parent on NFS if it appears
    absent."""
    if folder.is_dir():
        return True
    # On NFS, an earlier lookup can cache a negative dentry for `folder` (often for
    # `acdirmin=30s`). Reading `folder.parent` triggers close-to-open revalidation so a
    # newly created subfolder becomes visible immediately.
    with suppress(OSError):
        os.listdir(folder.parent)
    return folder.is_dir()


_log = logging.getLogger(__name__)


def _prune_empty_ancestors(folder: Path, staging_root: Path) -> None:
    """Remove empty parent directories of `folder` up to, but never including, `staging_root`."""
    root = Path(os.path.normpath(os.path.abspath(staging_root)))
    curr = Path(os.path.normpath(os.path.abspath(folder))).parent
    while curr != root and curr.is_relative_to(root):
        try:
            curr.rmdir()
        except OSError:
            break
        curr = curr.parent


def _staging_leftover_notes(leftover: Path | None) -> tuple[FilingNote, ...]:
    if leftover is None:
        return ()
    return (
        FilingNote(
            "staging-leftover",
            f"Staging folder {leftover} could not be removed; delete it by hand.",
            (leftover,),
        ),
    )


def _remove_staging_dir(folder: Path, *, staging_root: Path) -> tuple[Path | None, Path | None]:
    """Best-effort removal of `folder` (revalidating on NFS) plus empty ancestor pruning.
    Never raises `OSError`. Returns `(deleted, leftover)`."""
    if not _staging_dir_exists(folder):
        _prune_empty_ancestors(folder, staging_root)
        return None, None
    root_missing = False
    failed = False

    def _on_error(_func: Callable[..., object], path: str, exc: BaseException) -> None:
        nonlocal root_missing, failed
        if isinstance(exc, FileNotFoundError):
            if Path(path) == folder:
                root_missing = True
            return
        if isinstance(exc, OSError):
            failed = True
            _log.warning("could not remove staging path %s: %s", path, exc)
            return
        raise exc

    try:
        shutil.rmtree(folder, onexc=_on_error)
    except OSError as exc:
        failed = True
        _log.warning("could not remove staging folder %s: %s", folder, exc)

    if failed:
        return None, folder
    _prune_empty_ancestors(folder, staging_root)
    return (None, None) if root_missing else (folder, None)


def _missing(folder: Path, names: Sequence[str]) -> list[str]:
    """Expected basenames not in `folder`. When two discs share a basename, slskd renames the
    later one (appending a number), so a name expected twice needs that many lookalikes."""
    present = (
        [p.name for p in folder.iterdir() if p.is_file()] if _staging_dir_exists(folder) else []
    )
    missing: list[str] = []
    for name in dict.fromkeys(names):
        stem, dot, ext = name.rpartition(".")
        lookalikes = [
            p for p in present if p == name or (p.startswith(stem) and p.endswith(dot + ext))
        ]
        if name not in present or len(lookalikes) < names.count(name):
            missing.append(name)
    return missing


async def _filed_effects(
    s: Services,
    staging_subfolder: str,
    release: Release,
    adopted_from: Release | None,
    outcome: Filed,
) -> tuple[tuple[FilingNote, ...], ThinGenre | None]:
    """Clear blocking Flags, clean up Staging if unreferenced and audio-free, build notes,
    and attach Library paths to any thin-genre Flag."""
    s.store.clear_blocking_flags(release.id, staging_subfolder)
    if adopted_from is not None:
        s.store.clear_blocking_flags(adopted_from.id, staging_subfolder)
    leftover: Path | None = None
    if not s.store.staging_subfolder_in_use(staging_subfolder):
        folder = s.config.staging / staging_subfolder
        if _staging_dir_exists(folder):
            if not has_audio_files(folder):
                _, leftover = _remove_staging_dir(folder, staging_root=s.config.staging)
        else:
            _prune_empty_ancestors(folder, s.config.staging)
    adopted = (adopted_from, release) if adopted_from is not None else None
    notes = (
        *_filing_notes(outcome, s.config.download.quality, adopted=adopted),
        *_staging_leftover_notes(leftover),
    )
    thin, thin_notes = await settle_thin_genre(s, release, outcome.paths)
    return (*notes, *thin_notes), thin


def _filing_notes(
    filed: Filed,
    accepted: Sequence[QualityTier],
    *,
    adopted: tuple[Release, Release] | None = None,
) -> tuple[FilingNote, ...]:
    """Every note the report of a filed Release carries."""
    notes: list[FilingNote] = []
    if adopted is not None:
        original, target = adopted
        notes.append(
            FilingNote(
                "edition-adopted",
                f"Adopted {target.display_name} ({target.id}) "
                f"instead of pre-chosen {original.display_name} ({original.id})",
                (),
            )
        )
    rejected = [
        (f, tier) for f in filed.files if (tier := unaccepted_tier(f.format, f.bit_depth, accepted))
    ]
    if rejected:
        # The real bit depth beets read falls in a tier the user didn't accept.
        depths = sorted({f"{f.bit_depth}-bit ({tier})" for f, tier in rejected})
        notes.append(
            FilingNote(
                "quality-mismatch",
                f"The files are FLAC {', '.join(depths)}, a quality tier not in "
                "download.quality. They were filed anyway.",
                tuple(f.path for f, _ in rejected),
            )
        )
    notes += [
        FilingNote(
            "path-collision",
            f"{c.existing.name} was already in the Library; this one was filed as {c.filed.name}",
            (c.existing, c.filed),
        )
        for c in filed.collisions
    ]
    if filed.duration_matched:
        notes.append(
            FilingNote(
                "duration-matched",
                "Untagged bare-filename files were matched to the Release by track count and "
                "durations alone",
                (),
            )
        )
    if filed.left_in_staging:
        notes.append(
            FilingNote(
                "staging-leftover",
                f"{len(filed.left_in_staging)} filed file(s) could not be deleted from the "
                "Staging folder; remove them by hand",
                filed.left_in_staging,
            )
        )
    return tuple(notes)


def _parse_release_id(text: str) -> str | None:
    text = text.strip()
    if is_mbid(text):
        return text.lower()
    if match := _RELEASE_URL.match(text):
        return match.group(1).lower()
    return None


def _is_latin_letter(ch: str) -> bool:
    return unicodedata.category(ch).startswith("L") and "LATIN" in unicodedata.name(ch, "")


def _is_non_latin_letter(ch: str) -> bool:
    return unicodedata.category(ch).startswith("L") and "LATIN" not in unicodedata.name(ch, "")


def _latin_part(text: str) -> str | None:
    """For mixed non-Latin/Latin text, return its Latin-word portion if non-trivial."""
    cleaned = plain(text)
    if not any(_is_non_latin_letter(ch) for ch in cleaned):
        return None
    words = [w for w in cleaned.split() if any(_is_latin_letter(ch) for ch in w)]
    joined = " ".join(words)
    if sum(1 for ch in joined if _is_latin_letter(ch)) < 4:
        return None
    return joined


_SHORT_STOPWORDS = frozenset(
    {
        "the",
        "for",
        "and",
        "with",
        "from",
        "les",
        "des",
        "der",
        "die",
        "das",
        "und",
        "von",
        "del",
        "della",
        "vol",
        "nos",
    }
)
_ARTIST_SPLIT = re.compile(r"\s*(?:;|,|/|&|\bfeat\.?|\bwith\b)\s*", re.IGNORECASE)


def _short_fallback(artist: str, title: str) -> str | None:
    """Compact fallback (artist surnames + up to 3 distinctive title words) for long queries."""
    surnames: list[str] = []
    for segment in _ARTIST_SPLIT.split(artist):
        words = plain(segment).split()
        if words:
            surnames.append(words[-1])
    title_words = [
        w for w in plain(title).split() if len(w) >= 3 and w.casefold() not in _SHORT_STOPWORDS
    ][:3]
    parts = list(dict.fromkeys([*surnames[:3], *title_words]))
    full_words = plain(f"{artist} {title}").split()
    if len(full_words) < 5 or len(parts) < 2 or len(parts) >= len(full_words):
        return None
    return " ".join(parts)


def _search_texts(
    release: Release, track: Track | None = None, *, group_title: str | None = None
) -> list[str]:
    """Search texts in decreasing specificity: Track (if any), Release, Release group,
    mixed-script Latin fallbacks, and a short fallback for long artist+title queries."""
    texts = [plain(f"{release.artist} {track.title}")] if track else []
    texts.append(plain(f"{release.artist} {release.title}"))
    if release.year:
        texts.append(plain(f"{release.title} {release.year}"))
    if group_title:
        texts.append(plain(f"{release.artist} {group_title}"))
        if release.year:
            texts.append(plain(f"{group_title} {release.year}"))
    if track and (latin_track := _latin_part(track.title)):
        texts.append(latin_track)
    if latin_release := _latin_part(release.title):
        texts.append(latin_release)
    if group_title and (latin_group := _latin_part(group_title)):
        texts.append(latin_group)
    if short := _short_fallback(release.artist, group_title or release.title):
        texts.append(short)
    return list(dict.fromkeys(texts))


def _listed(things: Sequence[str]) -> str:
    """ "a", "a and b", "a, b and c"."""
    return " and ".join(filter(None, [", ".join(things[:-1]), things[-1]]))


def _searched_fields(terms: SearchTerms) -> str:
    """Format the non-empty search fields for a missing-release Flag reason."""
    parts = [
        f'{name}="{value}"'
        for name, value in (
            ("artist", terms.artist),
            ("release", terms.release),
            ("track", terms.track),
            ("query", terms.query),
        )
        if value
    ]
    return ", ".join(parts) if parts else "this"


def _question(release: Release, track: Track | None = None, *, fallback: bool = False) -> str:
    if fallback:
        what = track.title if track is not None else release.display_name
        return (
            f"The download of {what} failed. Which other Soulseek folder should be tried? "
            "Uploaders that already failed are left out."
        )
    if track is not None:
        return (
            f"Which Soulseek folder should {track.title} be downloaded from "
            f"(it files into {release.display_name})?"
        )
    return f"Which Soulseek folder should be downloaded for {release.display_name}?"


def _safe_folder_name(name: str) -> str:
    return _UNSAFE_PATH_CHARS.sub("_", name).strip(" .") or "Release"


def _transfer_failure(t: TransferStatus) -> FileFailure:
    reason = t.phase.value.replace("_", " ") + (f": {t.exception}" if t.exception else "")
    return FileFailure(remote_basename(t.filename), reason)
