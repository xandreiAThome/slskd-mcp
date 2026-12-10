"""The request → choose → download workflow, step by step."""

from __future__ import annotations

import logging
import os
import re
from collections.abc import Callable, Sequence
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

from slskd_mcp.domain import (
    Candidate,
    Download,
    Duplicate,
    Flag,
    NearMiss,
    RankingPrefs,
    Release,
    ReleaseGroup,
    ReleaseGroupSummary,
    SearchTerms,
    SharedFile,
    Track,
    Unavailable,
)
from slskd_mcp.duplicates import check as check_duplicates
from slskd_mcp.errors import (
    AuthRejected,
    InvalidArguments,
    NotFound,
    ServiceUnavailable,
)
from slskd_mcp.filing import target_folder
from slskd_mcp.flow._elsewhere import check_elsewhere, set_elsewhere_url
from slskd_mcp.flow._filing import (
    Failed,
    Filed,
    FilingOutcome,
    HeldDuplicate,
    StagedFiling,
    WeakMatch,
)
from slskd_mcp.flow._genre import (
    GenreFit,
    decide_genre,
    override_genres,
    queued_under,
    raise_thin_genre,
    refresh_thin,
    remove_overrides,
    retry_thin_genre,
)
from slskd_mcp.flow._resolve import (
    Ambiguous,
    NotFoundResult,
    Resolved,
    Wanted,
    ambiguous_question,
    musicbrainz_error_message,
    resolve_free_text,
    resolve_mbid,
    soulseek_target,
    track_on,
)
from slskd_mcp.flow._results import (
    PENDING_KINDS,
    CandidateChoice,
    ChoiceExpired,
    ChooseOutcome,
    ChoseTogether,
    Dismissed,
    DownloadReport,
    DuplicateChoice,
    DuplicateStopped,
    FiledItem,
    FilingFailedItem,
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
    UnavailableItem,
)
from slskd_mcp.flow._services import Services
from slskd_mcp.flow._staging import remove_staging_dir
from slskd_mcp.flow._tracker import DownloadTracker, leftovers_detail, queue_files
from slskd_mcp.genres import Decided, track_genres
from slskd_mcp.ids import new_id
from slskd_mcp.ranking import rank, track_file, unchecked
from slskd_mcp.search import override_search_texts, search_texts

CHOICE_TTL = 30 * 60.0
_log = logging.getLogger(__name__)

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


class Flow:
    """Holds the in-memory choices, which survive a rebuild of Services. Downloads are saved
    in state.db, so they survive a restart too."""

    def __init__(self, services: Callable[[], Services]) -> None:
        self._services = services
        self._choices: dict[str, _PendingChoice] = {}
        self._fallbacks: dict[str, NeedsChoice] = {}
        """By Download ID: the fallback shortlist offered for a failed Download. Held in memory
        like every choice; once its choices expire (or after a restart) it is searched again."""
        self._shortlists: dict[str, _CachedShortlist] = {}
        """By Download ID: remaining ranked Candidates from the search that produced this
        Download, reused on fallback before running a fresh Soulseek search."""
        self._tracker = DownloadTracker(
            services,
            find_fallback=self._find_fallback,
            forget_fallback=self._forget_fallback,
        )

    # --- lookup_release ------------------------------------------------------------

    async def lookup_release(self, item: RequestItem) -> LookupOutcome:
        """Stateless, MusicBrainz-only inspection of a Release, Release group, or Track."""
        s = self._services()
        try:
            return await self._lookup_one(s, item)
        except (ServiceUnavailable, AuthRejected) as e:
            message = str(e) if item.mbid else musicbrainz_error_message(e, track=bool(item.track))
            return ItemError(item.describe(), e.service, message)

    async def _lookup_one(self, s: Services, item: RequestItem) -> LookupOutcome:
        if item.mbid:
            result = await resolve_mbid(s.musicbrainz, item.mbid, item.track)
            if isinstance(result, NotFoundResult):
                return NotFoundItem(item.mbid, result.reason)
            return _lookup_resolved(result.release, None, result.track)
        wanted = Wanted(item.describe(), item.terms)
        if not (item.release or item.track or item.query):
            return NotFoundItem(wanted.input, "name a release, a track or a free-text query")
        found = await resolve_free_text(
            s.musicbrainz,
            wanted,
            preferred_countries=s.config.musicbrainz.preferred_countries,
        )
        if isinstance(found, NotFoundResult):
            return NotFoundItem((found.wanted or wanted).input, found.reason)
        if isinstance(found, Ambiguous):
            question = ambiguous_question(found.wanted, close=found.close)
            return LookupAmbiguous(found.wanted.input, question, tuple(found.groups))
        return _lookup_resolved(found.release, found.summary, found.track)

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
                message = (
                    str(e) if item.mbid else musicbrainz_error_message(e, track=bool(item.track))
                )
                results.append(ItemError(item.describe(), e.service, message))
        return results

    async def _request_one(
        self, s: Services, item: RequestItem, auto: bool, allow_duplicate: bool = False
    ) -> ItemResult:
        suggestion = _Suggestion(item.genres)
        if item.mbid:
            result = await resolve_mbid(s.musicbrainz, item.mbid, item.track)
            if isinstance(result, NotFoundResult):
                return NotFoundItem(item.mbid, result.reason)
            # A Release MBID names an edition, so it must match exactly: no other edition is
            # ranked, and the Release group's editions aren't browsed.
            search = _Search(
                result.release_group,
                result.release,
                result.track,
                auto,
                exact_edition=True,
                allow_duplicate=allow_duplicate,
                pinned_edition=True,
            )
            return await self._with_release(s, search, suggestion)
        wanted = Wanted(item.describe(), item.terms)
        if not (item.release or item.track or item.query):
            return NotFoundItem(wanted.input, "name a release, a track or a free-text query")

        found = await resolve_free_text(
            s.musicbrainz,
            wanted,
            preferred_countries=s.config.musicbrainz.preferred_countries,
        )
        if isinstance(found, NotFoundResult):
            if found.has_group:
                return NotFoundItem((found.wanted or wanted).input, found.reason)
            return await self._request_missing(
                s, item, found.wanted or wanted, found.reason, auto, suggestion, allow_duplicate
            )
        if isinstance(found, Ambiguous):
            question = ambiguous_question(found.wanted, close=found.close)
            offered = self._offer_groups(
                s, found.groups, found.wanted, auto, suggestion, allow_duplicate
            )
            return NeedsReleaseGroupChoice(found.wanted.input, question, offered)
        search = _Search(
            found.release_group,
            found.release,
            found.track,
            auto,
            exact_edition=False,
            allow_duplicate=allow_duplicate,
        )
        return await self._with_release(s, search, suggestion)

    async def _request_missing(
        self,
        s: Services,
        item: RequestItem,
        wanted: Wanted,
        reason: str,
        auto: bool,
        suggestion: _Suggestion,
        allow_duplicate: bool,
    ) -> ItemResult:
        """Nothing in MusicBrainz fits: offer what Discogs links, or raise the missing-release
        Flag."""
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
            [] if out_of_fallbacks else search_texts(release, track, group_title=group.title)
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
            _, leftover = self._tracker.drop_download(s, tried.replaces)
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
        prefs = RankingPrefs(quality=s.config.download.quality)
        searched: list[str] = []
        candidates = ()
        for text in override_search_texts(terms.artist or "", title):
            searched.append(text)
            candidates = unchecked(wanted, await s.slskd.search(text), prefs)
            if candidates:
                break
        if not candidates:
            return OverrideUnavailableItem(flag.subject, flag.id, tuple(searched))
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
        batch = await queue_files(s, candidate, files, subfolder)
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
            _, leftover = self._tracker.drop_download(s, tried.replaces)
        s.store.save_download(download)
        self._tracker.wake()
        if missing_flag_id is None:
            s.store.clear_unavailables(release.release_group_id, track)
        if genre is None:
            return Queued(download, leftover=leftover)
        return Queued(
            download,
            await queued_under(s, release, genre, save_genres=self._tracker.update_genres),
            leftover=leftover,
        )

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

    # --- Downloads: the DownloadTracker ----------------------------------------------

    def _forget_fallback(self, download_id: str) -> None:
        """Forget a Download's fallback offer and cached shortlist (a tracker call)."""
        self._fallbacks.pop(download_id, None)
        self._shortlists.pop(download_id, None)

    async def _find_fallback(self, download: Download, auto: bool) -> ItemResult:
        """The tracker's `find_fallback`: a live fallback offer if one stands, else a fresh
        search leaving out every uploader that failed for this Download."""
        s = self._services()
        if (offer := self._live_fallback(s, download)) is not None:
            return offer
        return await self._fallback_search(s, download, auto)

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
        uploader that failed for it. A shortlist keeps `d` awaiting its choice (the tracker
        writes that field from the result)."""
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
            self._fallbacks[d.id] = result
        return result

    async def check_downloads(
        self, wait_seconds: float = 0, download_ids: Sequence[str] | None = None
    ) -> list[DownloadReport]:
        return await self._tracker.check_downloads(wait_seconds, download_ids)

    def poll_interval_for_active(self) -> float | None:
        """Current poller sleep interval in seconds, or None when idle (no active Downloads)."""
        return self._tracker.poll_interval_for_active()

    async def poll_once(self) -> list[DownloadReport]:
        """Run one background poll pass over all active Downloads, buffering any outcomes."""
        return await self._tracker.poll_once()

    async def run_poller(self) -> None:
        """In-process background poller: sleeps on an Event when idle (zero CPU, zero HTTP),
        and polls active Downloads at 5s for the first 30s after queueing then 20s."""
        await self._tracker.run_poller()

    async def manage_download(
        self, download_id: str, action: ManageAction
    ) -> ManageDownloadOutcome:
        """`cancel`: cancel the transfers, delete the Staging folder and the record. `switch`:
        cancel the transfers, then fall back to a new Candidate, always offered as a
        shortlist; the folder and record go once one is queued. For a `duplicate` Download,
        `discard` deletes the staged folder and the record, and `file_anyway` files it
        beside the existing copy."""
        return await self._tracker.act(download_id, action)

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
                # The 503 hint is about a free-text search; a retry with an mbid, or of a Flag
                # that looks a Release ID up, has nothing to search by hand.
                if isinstance(target, Flag) and target.kind == "missing-release" and mbid is None:
                    message = musicbrainz_error_message(
                        e, track=bool(target.request and target.request.track)
                    )
                else:
                    message = str(e)
                outcome = ItemError(target.name, e.service, message)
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
            deleted, leftover = remove_staging_dir(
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
                    pinned = await resolve_mbid(s.musicbrainz, mbid)
                    if isinstance(pinned, NotFoundResult):
                        return NotFoundItem(mbid, pinned.reason)
                    release = pinned.release
                    if track is not None:
                        track = track_on(release, {track.recording_id}, track.title)
                if release is None or flag.staging_subfolder is None:
                    return NotFoundItem(flag.subject, "this Flag has no staged Release to file")
                return await self._retry_staged_flag(
                    s,
                    flag,
                    release,
                    track,
                    flag.genres,
                    pinned_edition=pinned_edition,
                    explicit_pin=mbid is not None,
                )
            case "missing-release" if flag.staging_subfolder is not None:
                # An override download is staged: import it once MusicBrainz has the Release,
                # found again from the original request, or pinned by the mbid.
                resolved: tuple[Release, Track | None] | NotFoundItem | Flagged
                if mbid is None:
                    resolved = await self._resolve_request(s, flag)
                else:
                    title = flag.request.track if flag.request else None
                    pinned = await resolve_mbid(s.musicbrainz, mbid, title)
                    resolved = (
                        NotFoundItem(mbid, pinned.reason)
                        if isinstance(pinned, NotFoundResult)
                        else (pinned.release, pinned.track)
                    )
                if isinstance(resolved, NotFoundItem | Flagged):
                    return resolved
                # Nothing was decided for an override download: decide the genre now.
                release, track = resolved
                return await self._file_deciding_genre(
                    s, flag, release, track, pinned_edition=mbid is not None
                )
            case "missing-release":
                item = (
                    replace(_request_item(flag), mbid=mbid)
                    if mbid is not None
                    else _request_item(flag)
                )
                result = await self._request_one(s, item, s.config.auto_download)
                if not isinstance(result, Flagged | NotFoundItem | ItemError):
                    # Resolved in MusicBrainz: the normal request flow takes over.
                    s.store.delete_flag(flag.id)
                return result
            case "thin-genre":
                return await retry_thin_genre(s, flag, save_genres=self._tracker.update_genres)

    async def _resolve_request(
        self, s: Services, flag: Flag
    ) -> tuple[Release, Track | None] | Flagged:
        """The Release (and single Track) a missing-release Flag's original request names, now
        that MusicBrainz may have it; else the Flag, still standing."""
        item = _request_item(flag)
        result = await resolve_free_text(
            s.musicbrainz,
            Wanted(item.describe(), item.terms),
            still=True,
            preferred_countries=s.config.musicbrainz.preferred_countries,
        )
        if isinstance(result, Resolved):
            return result.release, result.track
        if isinstance(result, Ambiguous):
            groups = ", ".join(f"{g.title} ({g.id})" for g in result.groups)
            reason = (
                "MusicBrainz has several Release groups that could be it: "
                f"{groups}. Retry with the MBID of the one that is right."
            )
        else:
            reason = result.reason
        return Flagged(flag.subject, reason, STAGED_MISSING_HINT, flag.id)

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
        return await self._retry_staged_flag(
            s, flag, release, track, genre.decided.genres, pinned_edition=pinned_edition
        )

    async def _retry_staged_flag(
        self,
        s: Services,
        flag: Flag,
        release: Release,
        track: Track | None,
        genres: tuple[str, ...],
        *,
        pinned_edition: bool = False,
        explicit_pin: bool = False,
    ) -> FiledItem | FilingFailedItem | Flagged:
        """Import a Flag's staged folder as `release`, under `genres`. Filing clears its
        blocking Flags; a weak match leaves (or turns it into) a weak-match Flag on the
        folder, which keeps the genres."""
        assert flag.staging_subfolder is not None
        outcome = await self._tracker.file_once(
            s,
            StagedFiling(
                folder=s.config.staging / flag.staging_subfolder,
                release=release,
                track=track,
                wanted=release,
                pinned_edition=pinned_edition,
                allow_duplicate=flag.allow_duplicate,
                genres=genres,
            ),
        )
        return self._staged_outcome(
            s, flag, outcome, pinned_edition=pinned_edition, explicit_pin=explicit_pin
        )

    def _staged_outcome(
        self,
        s: Services,
        flag: Flag,
        outcome: FilingOutcome,
        *,
        pinned_edition: bool,
        explicit_pin: bool,
    ) -> FiledItem | FilingFailedItem | Flagged:
        """Map a retried filing's outcome. Filing again would collide with files the undo left
        in the Ready folder, so such a Flag is dropped and not tried again."""

        def pinned(flag: Flag, release: Release, track: Track | None) -> Flag:
            if not explicit_pin:
                return flag
            return replace(flag, release=release, track=track, pinned_edition=pinned_edition)

        match outcome:
            case Filed(release=release, paths=paths, notes=notes, thin_genre=thin):
                s.store.delete_flag(flag.id)
                return FiledItem(release, paths, notes, thin)
            case HeldDuplicate(release=release, track=track, duplicates=duplicates):
                reason = _already_filed_reason(release, duplicates)
                s.store.save_flag(pinned(replace(flag, reason=reason), release, track))
                return Flagged(flag.subject, reason, ALREADY_FILED_HINT, flag.id, flag.kind)
            case WeakMatch(release=release, track=track, genres=genres, reason=reason):
                if flag.kind != "weak-match":
                    s.store.delete_flag(flag.id)
                weak = s.store.raise_flag(
                    replace(
                        flag,
                        id=new_id("fl") if flag.kind != "weak-match" else flag.id,
                        kind="weak-match",
                        reason=reason,
                        release=release,
                        track=track,
                        request=None,
                        genres=genres,
                        pinned_edition=pinned_edition,
                    )
                )
                return Flagged(flag.subject, reason, RETRY_HINT, weak.id, "weak-match")
            case Failed(release=release, track=track, reason=reason, leftovers=leftovers):
                if leftovers:
                    s.store.delete_flag(flag.id)
                    return FilingFailedItem(
                        flag.subject, leftovers_detail(reason, leftovers), leftovers
                    )
                # Kept, and retried only when the user asks again.
                s.store.save_flag(pinned(replace(flag, reason=reason), release, track))
                hint = FILING_RETRY_HINT if flag.kind == "filing-failed" else RETRY_HINT
                return Flagged(flag.subject, reason, hint, flag.id, flag.kind)
            case _:
                raise AssertionError(f"unexpected filing outcome: {outcome!r}")


def _already_filed_reason(release: Release, duplicates: Sequence[Duplicate]) -> str:
    """Why a staged folder was held: where its copies already are."""
    where = ", ".join(d.path or d.title for d in duplicates)
    return f"{release.display_name} is already filed, at {where}"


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


def _lookup_resolved(
    release: Release, summary: ReleaseGroupSummary | None, track: Track | None
) -> LookupResolved:
    """The stateless lookup of a Release; `summary`, when a search had it, fills the gaps."""
    return LookupResolved(
        release=release,
        release_group_mbid=release.release_group_id or (summary.id if summary else ""),
        primary_type=release.primary_type or (summary.primary_type if summary else None),
        secondary_types=release.secondary_types or (summary.secondary_types if summary else ()),
        tracks=release.tracks,
        track=track,
    )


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
