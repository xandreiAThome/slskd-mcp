"""The request → choose → download workflow, step by step."""

from __future__ import annotations

import re
import shutil
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

import anyio

from slskd_mcp.domain import (
    Candidate,
    Download,
    Flag,
    FlagKind,
    GenreOverride,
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
from slskd_mcp.errors import (
    AuthRejected,
    FilingFailed,
    InvalidArguments,
    LearnedGenresUnreadable,
    NotFound,
    ServiceUnavailable,
)
from slskd_mcp.filing import Filed, ToFile, WeakMatch, target_folder
from slskd_mcp.flow._resolve import (
    Wanted,
    find_release_groups,
    find_track,
    soulseek_target,
    track_on,
)
from slskd_mcp.flow._results import (
    PENDING_KINDS,
    UNDERWAY,
    CandidateChoice,
    ChoiceExpired,
    ChooseOutcome,
    ChoseTogether,
    Dismissed,
    DownloadReport,
    DownloadState,
    FiledItem,
    FileFailure,
    FilingFailedItem,
    FilingNote,
    Flagged,
    GenreChoice,
    GenreOverridden,
    ItemError,
    ItemResult,
    NeedsChoice,
    NeedsGenreChoice,
    NeedsOverrideChoice,
    NeedsReleaseGroupChoice,
    NotFoundItem,
    OverrideRemoved,
    OverrideUnavailableItem,
    Pending,
    PendingAction,
    PendingKind,
    PendingOutcome,
    Queued,
    QueueFailed,
    ReleaseGroupChoice,
    RequestItem,
    Retagged,
    StillThin,
    ThinGenre,
    UnavailableItem,
)
from slskd_mcp.flow._services import Services
from slskd_mcp.flow._text import plain
from slskd_mcp.genres import (
    DEFAULT_TABLE,
    Decided,
    GenreDecision,
    GenreMapping,
    GenreSources,
    Unclear,
    decide,
)
from slskd_mcp.ids import new_id
from slskd_mcp.ranking import rank, track_file, unaccepted_tier, unchecked
from slskd_mcp.state import LearnedGenres

CHOICE_TTL = 30 * 60.0
MAX_WAIT = 30.0
POLL_INTERVAL = 2.0
STAGING_RECHECKS = (0.5, 1.0, 2.0)
"""slskd marks a transfer Succeeded slightly before it moves the file; look again briefly."""
FILING_ATTEMPTS = 3
"""Failed filings in a row before a Download is held in Staging under a filing-failed Flag."""

_UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
_MBID = re.compile(rf"^{_UUID}$")
_RELEASE_URL = re.compile(
    rf"^https?://(?:[\w-]+\.)?musicbrainz\.org/release/({_UUID})(?:[/?#].*)?$"
)
_UNSAFE_PATH_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


MISSING_HINT = (
    "No Discogs check ran. Search the web for it: if it exists, it can be added to "
    "MusicBrainz and requested again."
)
STAGED_MISSING_HINT = (
    "The files stay in the Staging folder. Once the Release is in MusicBrainz, retry: the "
    "original request is resolved again, or pass its MusicBrainz Release ID (mbid). Or dismiss "
    "it (delete_files removes the folder)."
)
RETRY_HINT = (
    "The files stay in the Staging folder. Retry with the right MusicBrainz Release ID (mbid), "
    "or dismiss it (delete_files removes the folder)."
)

FILING_RETRY_HINT = (
    "The files stay in the Staging folder. Fix the cause (the Library is writable, the disk "
    "has room), then retry, or dismiss it (delete_files removes the folder)."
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

    top_genre: str | None = None
    genres: tuple[str, ...] = ()


@dataclass(frozen=True)
class _QueueCandidate:
    candidate: Candidate
    track: Track | None
    genre: Decided
    genre_suggested: bool
    thin: ThinGenre | None


@dataclass(frozen=True)
class _ContinueWithGroup:
    release_group: ReleaseGroupSummary
    wanted: Wanted
    auto: bool
    suggestion: _Suggestion


@dataclass(frozen=True)
class _SearchWithGenre:
    """After the genre choice: search Soulseek for the Release."""

    group: ReleaseGroup
    release: Release
    track: Track | None
    auto: bool
    exact_edition: bool


@dataclass(frozen=True)
class _FileStagedWithGenre:
    """After the genre choice: file a retried missing-release Flag's staged folder."""

    flag_id: str
    release: Release
    track: Track | None


@dataclass(frozen=True)
class _GenreChosen:
    top_genre: str
    unclear: Unclear
    then: _SearchWithGenre | _FileStagedWithGenre


@dataclass(frozen=True)
class _ChooseEach:
    """Make each of these choices that is still open."""

    choice_ids: tuple[str, ...]


@dataclass(frozen=True)
class _SearchForOverride:
    """Search Soulseek for a Release missing from MusicBrainz, to download it unchecked."""

    flag_id: str
    input: str
    terms: SearchTerms


@dataclass(frozen=True)
class _QueueOverride:
    candidate: Candidate
    flag_id: str


_OnChoose = (
    _QueueCandidate
    | _ContinueWithGroup
    | _GenreChosen
    | _ChooseEach
    | _SearchForOverride
    | _QueueOverride
)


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
        self._filing = anyio.Lock()
        self._retrying = anyio.Lock()
        self._checks_underway = 0
        """check_downloads calls underway."""
        self._settled_reports: dict[str, DownloadReport] = {}
        """The final report of each Download no longer followed, for a check that overlapped
        the one that settled it. Only overlapping checks can need one, so it is emptied when
        no check is underway."""
        self._unmoved: dict[str, tuple[FileFailure, ...]] = {}
        """By batch ID: the Succeeded files of a settled batch found missing from Staging after
        the brief re-check. A settled batch doesn't change, so the re-check runs once."""

    # --- request_release -----------------------------------------------------------

    async def request(
        self, items: Sequence[RequestItem], auto_download: bool | None = None
    ) -> list[ItemResult]:
        s = self._services()
        auto = s.config.auto_download if auto_download is None else auto_download
        results: list[ItemResult] = []
        for item in items:
            try:
                results.append(await self._request_one(s, item, auto))
            except (ServiceUnavailable, AuthRejected) as e:
                results.append(ItemError(item.describe(), e.service, str(e)))
        return results

    async def _request_one(self, s: Services, item: RequestItem, auto: bool) -> ItemResult:
        suggestion = _Suggestion(item.genre, item.genres)
        if item.mbid:
            return await self._request_by_mbid(s, item.mbid, auto, suggestion)
        wanted = Wanted(item.describe(), item.terms)
        if not (item.release or item.track or item.query):
            return NotFoundItem(wanted.input, "name a release, a track or a free-text query")

        # 1. Resolve
        find = find_track if item.track else find_release_groups
        found = await find(s.musicbrainz, wanted)
        groups, wanted = found.groups, found.wanted
        if not groups:
            # The Discogs check comes later.
            reason = (
                f"MusicBrainz has no official Release matching this, after {_listed(found.tried)}"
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
                    top_genre=item.genre,
                    genres=item.genres,
                )
            )
            [override] = self._hold(s, [_SearchForOverride(flag.id, flag.subject, item.terms)])
            return Flagged(wanted.input, reason, MISSING_HINT, flag.id, override_choice_id=override)
        if len(groups) > 1 or found.close:
            question = (
                f"MusicBrainz has nothing named exactly {wanted.input}. Did you mean one of these?"
                if found.close
                else f"Which of these did you mean by {wanted.input}?"
            )
            return NeedsReleaseGroupChoice(
                wanted.input, question, self._offer_groups(s, groups, wanted, auto, suggestion)
            )
        return await self._with_release_group(s, groups[0], wanted, auto, suggestion)

    async def _request_by_mbid(
        self, s: Services, text: str, auto: bool, suggestion: _Suggestion
    ) -> ItemResult:
        mbid = _parse_release_id(text)
        if mbid is None:
            return NotFoundItem(text, "not a MusicBrainz Release ID or release URL")
        release = await s.musicbrainz.lookup_release(mbid)
        if release is None:
            return NotFoundItem(text, "MusicBrainz has no Release with this ID")
        # A Release MBID names an edition, so it must match exactly: no other edition is
        # ranked, and the Release group's editions aren't browsed.
        group = ReleaseGroup(release.release_group_id, release.title, release.artist, (release,))
        return await self._with_release(
            s, group, release, None, auto, suggestion, exact_edition=True
        )

    async def _with_release_group(
        self,
        s: Services,
        summary: ReleaseGroupSummary,
        wanted: Wanted,
        auto: bool,
        suggestion: _Suggestion,
    ) -> ItemResult:
        found = await soulseek_target(s.musicbrainz, summary, wanted)
        if found is None:
            what = "with this Track " if wanted.terms.track else ""
            return NotFoundItem(
                wanted.input,
                f"MusicBrainz lists no Release {what}in {summary.artist} - {summary.title}",
            )
        return await self._with_release(
            s, found.group, found.release, found.track, auto, suggestion, exact_edition=False
        )

    async def _with_release(
        self,
        s: Services,
        group: ReleaseGroup,
        release: Release,
        track: Track | None,
        auto: bool,
        suggestion: _Suggestion,
        *,
        exact_edition: bool,
    ) -> ItemResult:
        # 2. Genre: decided before anything downloads.
        decision = await _decide_genre(s, release, suggestion.genres)
        suggested = False
        if isinstance(decision, Unclear):
            top = (
                _genre_mapping(s).top_level(suggestion.top_genre)
                if auto and suggestion.top_genre
                else None
            )
            if top is None:
                then = _SearchWithGenre(group, release, track, auto, exact_edition)
                return self._offer_genres(s, decision, then)
            decision, suggested = decision.settle(top), True
        return await self._find_on_soulseek(
            s,
            group,
            release,
            track,
            auto,
            decision,
            exact_edition=exact_edition,
            genre_suggested=suggested,
        )

    def _offer_genres(
        self, s: Services, unclear: Unclear, then: _SearchWithGenre | _FileStagedWithGenre
    ) -> NeedsGenreChoice:
        """Ask which Top-level genre fits; choosing one continues with `then`."""
        held = self._hold(s, [_GenreChosen(top, unclear, then) for top in unclear.candidates])
        choices = tuple(
            GenreChoice(c, top) for c, top in zip(held, unclear.candidates, strict=True)
        )
        name = then.release.display_name
        if not unclear.genres:
            question = f"No source lists a genre for {name}. Which Top-level genre fits it?"
        elif not unclear.tied:
            question = (
                f"{name} is listed as {', '.join(unclear.genres)}, which no Top-level genre "
                "covers clearly. Which one fits?"
            )
        else:
            question = (
                f"{name} is listed as {', '.join(unclear.genres)}, which fits "
                f"{' and '.join(unclear.candidates)} equally. Which one should it be filed under?"
            )
        return NeedsGenreChoice(then.release, question, choices, unclear.genres, then.track)

    async def _find_on_soulseek(
        self,
        s: Services,
        group: ReleaseGroup,
        release: Release,
        track: Track | None,
        auto: bool,
        genre: Decided,
        *,
        exact_edition: bool,
        genre_suggested: bool = False,
    ) -> ItemResult:
        # 4. Search and 5. Rank
        prefs = RankingPrefs(
            quality=s.config.download.quality,
            duration_tolerance_s=s.config.download.duration_tolerance,
            exact_edition=exact_edition,
        )
        searched: list[str] = []
        candidates: tuple[Candidate, ...] = ()
        near_miss = None
        for text in _search_texts(release, track):
            searched.append(text)
            responses = await s.slskd.search(text)
            ranking = await rank(group, release.id, responses, prefs, s.slskd.list_folder)
            candidates = ranking.candidates
            near_miss = near_miss or ranking.near_miss
            if candidates:
                break
        if not candidates:
            now = s.clock.now()
            entry = s.store.save_unavailable(
                Unavailable(
                    id=new_id("un"),
                    release=release,
                    top_genre=genre.top_genre,
                    near_miss=near_miss,
                    first_seen=now,
                    last_tried=now,
                    track=track,
                )
            )
            return UnavailableItem(release, near_miss, tuple(searched), entry.id, track)

        # 6. Confirm, or queue the top Candidate
        thin = _thin_genre(s, release, genre)
        if auto:
            return await self._queue(
                s, candidates[0], track, genre=genre, genre_suggested=genre_suggested, thin=thin
            )
        shortlist = candidates[: s.config.download.shortlist_size]
        held = self._hold(
            s, [_QueueCandidate(c, track, genre, genre_suggested, thin) for c in shortlist]
        )
        choices = tuple(
            CandidateChoice(choice_id, c, recommended=i == 0)
            for i, (choice_id, c) in enumerate(zip(held, shortlist, strict=True))
        )
        custom = s.config.layout_custom.format if s.config.layout_custom else None
        target = target_folder(s.config.layout, release, genre.top_genre, custom)
        return NeedsChoice(
            release, _question(release, track), choices, genre.top_genre, target, track, thin
        )

    def _offer_groups(
        self,
        s: Services,
        groups: Sequence[ReleaseGroupSummary],
        wanted: Wanted,
        auto: bool,
        suggestion: _Suggestion,
    ) -> tuple[ReleaseGroupChoice, ...]:
        held = self._hold(s, [_ContinueWithGroup(g, wanted, auto, suggestion) for g in groups])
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

    async def choose(self, choice_id: str, remember: bool = True) -> ChooseOutcome:
        """Continue where the choice was offered. For a genre choice, `remember` saves the
        chosen fit of the specific genres the table didn't cover, as learned mappings."""
        s = self._services()
        self._drop_expired(s)
        pending = self._choices.get(choice_id)
        if pending is None:
            return ChoiceExpired(choice_id)
        for sibling in [c for c, p in self._choices.items() if p.offer_id == pending.offer_id]:
            del self._choices[sibling]
        match pending.on_choose:
            case _QueueCandidate(candidate, track, genre, suggested, thin):
                return await self._queue(
                    s, candidate, track, genre=genre, genre_suggested=suggested, thin=thin
                )
            case _ContinueWithGroup(group, wanted, auto, suggestion):
                return await self._with_release_group(s, group, wanted, auto, suggestion)
            case _GenreChosen(top_genre, unclear, then):
                if remember:
                    LearnedGenres.in_folder(s.config.data_folder).remember(
                        unclear.fits(top_genre)
                    )
                return await self._with_genre(s, choice_id, unclear.settle(top_genre), then)
            case _ChooseEach(choice_ids):
                return await self._choose_each(choice_id, choice_ids)
            case _SearchForOverride():
                return await self._offer_override(s, pending.on_choose)
            case _QueueOverride(candidate, flag_id):
                if s.store.flag(flag_id) is None:
                    return ChoiceExpired(choice_id)
                return await self._queue(s, candidate, missing_flag_id=flag_id)

    async def _with_genre(
        self,
        s: Services,
        choice_id: str,
        genre: Decided,
        then: _SearchWithGenre | _FileStagedWithGenre,
    ) -> ChooseOutcome:
        match then:
            case _SearchWithGenre(group, release, track, auto, exact_edition):
                return await self._find_on_soulseek(
                    s, group, release, track, auto, genre, exact_edition=exact_edition
                )
            case _FileStagedWithGenre(flag_id, release, track):
                flag = s.store.flag(flag_id)
                if flag is None or flag.staging_subfolder is None:
                    return ChoiceExpired(choice_id)
                return await self._file_resolved(s, flag, release, track, genre)

    async def _offer_override(
        self, s: Services, search: _SearchForOverride
    ) -> NeedsOverrideChoice | OverrideUnavailableItem:
        """The missing-release override: Soulseek folders for the request, unchecked."""
        terms = search.terms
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
            return OverrideUnavailableItem(search.input, search.flag_id, (text,))
        shortlist = candidates[: s.config.download.shortlist_size]
        held = self._hold(s, [_QueueOverride(c, search.flag_id) for c in shortlist])
        choices = tuple(
            CandidateChoice(choice_id, c, recommended=i == 0)
            for i, (choice_id, c) in enumerate(zip(held, shortlist, strict=True))
        )
        question = (
            f"MusicBrainz has no {search.input}, so these folders can't be checked for "
            "completeness. Which one should be downloaded and held in the Staging folder?"
        )
        return NeedsOverrideChoice(search.input, question, choices)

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
        genre: Decided | None = None,
        genre_suggested: bool = False,
        thin: ThinGenre | None = None,
        missing_flag_id: str | None = None,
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
        download = Download(
            id=new_id("dl"),
            batch_id=batch.batch_id,
            release=release,
            candidate=candidate,
            staging_subfolder=subfolder,
            enqueue_failures=batch.failures,
            queued_at=s.clock.now(),
            top_genre=genre.top_genre if genre else "",
            genres=genre.genres if genre else (),
            track=track,
            missing_flag_id=missing_flag_id,
        )
        s.store.save_download(download)
        if missing_flag_id is None:
            s.store.clear_unavailables(release.release_group_id, track)
        if thin is not None:
            thin = _raise_thin_genre(s, release, thin)
        elif genre is not None and not _is_thin(s, release):
            try:
                await _no_longer_thin(s, release.release_group_id, genre.genres)
            except FilingFailed:
                pass  # the Flag stays; retrying it rewrites the tags
        return Queued(download, genre_suggested, thin)

    def _staging_subfolder(self, s: Services, release: Release) -> str:
        base = _safe_folder_name(release.display_name)
        taken = s.store.staging_subfolders()
        name, n = base, 1
        while name in taken or (s.config.staging / name).exists():
            n += 1
            name = f"{base} ({n})"
        return name

    # --- check_downloads -----------------------------------------------------------

    async def check_downloads(
        self, wait_seconds: float = 0, download_ids: Sequence[str] | None = None
    ) -> list[DownloadReport]:
        s = self._services()
        self._checks_underway += 1
        try:
            return await self._check_downloads(s, wait_seconds, download_ids)
        finally:
            self._checks_underway -= 1
            if not self._checks_underway:
                self._settled_reports.clear()

    async def _check_downloads(
        self, s: Services, wait_seconds: float, download_ids: Sequence[str] | None
    ) -> list[DownloadReport]:
        if download_ids is None:
            downloads = s.store.downloads()
        else:
            found = {i: s.store.download(i) for i in download_ids}
            unknown = [i for i, d in found.items() if d is None]
            if unknown:
                raise NotFound(f"no Download with ID {', '.join(unknown)}")
            downloads = [d for d in found.values() if d is not None]

        deadline = s.clock.monotonic() + min(max(wait_seconds, 0), MAX_WAIT)
        while True:
            # A retry replaces a Download with one following the new batch.
            downloads = [s.store.download(d.id) or d for d in downloads]
            reports = [await self._report(s, d) for d in downloads]
            settled = any(r.state not in UNDERWAY for r in reports)
            remaining = deadline - s.clock.monotonic()
            if settled or remaining <= 0 or not downloads:
                return reports
            await s.clock.sleep(min(POLL_INTERVAL, remaining))

    async def _report(self, s: Services, d: Download) -> DownloadReport:
        folder = s.config.staging / d.staging_subfolder
        latest = await s.slskd.batch_status(d.batch_id)
        if latest is None:
            failure = FileFailure("*", "slskd no longer knows this batch")
            return DownloadReport(
                d, "failed", percent=0.0, speed=0.0, path=folder, failures=(failure,)
            )

        every_file = [*d.arrived, *latest]
        total = sum(t.size for t in every_file) or 1
        done = sum(t.bytes_transferred for t in every_file)
        percent = round(100 * done / total, 1)
        speed = sum(t.average_speed for t in every_file if t.is_in_progress)
        if not all(t.is_completed for t in latest):
            underway: DownloadState = "retrying" if d.retries else "in_progress"
            return DownloadReport(d, underway, percent=percent, speed=speed, path=folder)

        failed = [t for t in latest if not t.is_succeeded]
        failures = [
            FileFailure(remote_basename(f.filename), f"not queued: {f.message}")
            for f in d.enqueue_failures
        ]
        failures += [_transfer_failure(t) for t in failed]
        succeeded = [*d.arrived, *(t for t in latest if t.is_succeeded)]
        unmoved = self._unmoved.get(d.batch_id)
        if unmoved is None:
            unmoved = tuple(await self._missing_from_staging(s, folder, succeeded))
            if unmoved:
                self._unmoved[d.batch_id] = unmoved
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
                )
        if failures:
            return DownloadReport(
                d, "failed", percent=percent, speed=0.0, path=folder, failures=tuple(failures)
            )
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
        return _flagged_report(d, folder, "missing-release", flag_id, detail)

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
            if (done := self._settled_reports.get(d.id)) is not None:
                return done
            report = await self._file_unlocked(s, d, folder)
            if s.store.download(d.id) is None:
                self._settled_reports[d.id] = report
            return report

    async def _file_unlocked(self, s: Services, d: Download, folder: Path) -> DownloadReport:
        try:
            outcome = await s.filer.file(
                ToFile(
                    release=d.release,
                    folder=folder,
                    top_genre=d.top_genre,
                    genres=d.genres,
                    track=d.track,
                )
            )
        except FilingFailed as e:
            if not e.leftovers:
                return self._filing_failed(s, d, folder, e)
            # Filing again would collide with the leftovers, so the Download is reported once,
            # like a weak match; its files are still in Staging.
            s.store.delete_download(d.id)
            stuck = ", ".join(str(p) for p in e.leftovers)
            return _settled(
                d,
                folder,
                "filing_failed",
                detail=f"{e}. Not tried again: the undo left {stuck} in the Library; "
                "remove them by hand, then re-request the Release",
            )
        # Its record is deleted once filed, or once held as a weak match: the Flag follows the
        # staged folder from then on, and the Download is reported once.
        s.store.delete_download(d.id)
        match outcome:
            case WeakMatch():
                return _hold_staged(s, d, folder, "weak-match", outcome.reason, outcome.reason)
            case Filed():
                s.store.clear_blocking_flags(d.release.id, d.staging_subfolder)
                notes = _filing_notes(outcome, s.config.download.quality)
                thin = _attach_to_thin_genre(s, d.release, outcome.paths)
                return _settled(
                    d,
                    folder,
                    "filed",
                    library_paths=outcome.paths,
                    notes=notes,
                    thin_genre=thin,
                )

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
        self, s: Services, folder: Path, transfers: Sequence[TransferStatus]
    ) -> list[FileFailure]:
        """The Succeeded `transfers` whose file isn't in `folder`, with slskd's `exception`
        (such as "Access to the path … is denied.") as part of the reason."""
        names = [remote_basename(t.filename) for t in transfers]
        missing = _missing(folder, names)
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
    ) -> list[tuple[str, PendingOutcome]]:
        """Retry or dismiss the Flags and Unavailables named by `ids`, by `kind`, or `every`
        one; or accept the genres of the Release groups of thin-genre Flags with a genre
        override (`override_genre`), or remove overrides named by Release group ID
        (`remove_override`).

        A retry is only ever made on request. `last_tried_before` keeps entries not tried
        since; `mbid` pins a retry of one entry to a MusicBrainz Release. Returns one outcome
        per entry, by its ID."""
        s = self._services()
        if action == "remove_override":
            return _remove_overrides(s, ids, kind, every)
        if action == "override_genre":
            return await _override_genres(s, ids, kind, every)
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

    def _dismiss(self, s: Services, target: Flag | Unavailable, delete_files: bool) -> Dismissed:
        if isinstance(target, Unavailable):
            s.store.delete_unavailable(target.id)
            return Dismissed(target.id)
        s.store.delete_flag(target.id)
        if not (delete_files and target.blocking and target.staging_subfolder):
            return Dismissed(target.id)
        folder = s.config.staging / target.staging_subfolder
        if not folder.is_dir():
            return Dismissed(target.id)
        shutil.rmtree(folder)
        return Dismissed(target.id, deleted=folder)

    async def _retry_entry(
        self, s: Services, target: Flag | Unavailable, mbid: str | None
    ) -> PendingOutcome:
        if isinstance(target, Unavailable):
            # Searched and ranked again through the normal Candidate choice, or queued under
            # auto_download; still unavailable counts another attempt.
            release = target.release
            group = ReleaseGroup(
                release.release_group_id, release.title, release.artist, (release,)
            )
            # The saved Top-level genre is reused; the tag's genres come from the saved
            # Release's own MusicBrainz genres.
            found = _decide_from(s, GenreSources(release.release_group_genres, release.genres))
            genre = Decided(target.top_genre, found.genres, found.source)
            return await self._find_on_soulseek(
                s,
                group,
                release,
                target.track,
                s.config.auto_download,
                genre,
                exact_edition=False,
            )
        outcome = await self._retry_flag(s, target, mbid)
        if (still := s.store.flag(target.id)) is not None:
            s.store.save_flag(replace(still, last_tried=s.clock.now(), attempts=still.attempts + 1))
        return outcome

    async def _retry_flag(self, s: Services, flag: Flag, mbid: str | None) -> PendingOutcome:
        match flag.kind:
            case "weak-match" | "filing-failed":
                release, track = flag.release, flag.track
                if mbid is not None:
                    pinned = await self._pinned(s, mbid)
                    if isinstance(pinned, NotFoundItem):
                        return pinned
                    release = pinned
                    if track is not None:
                        track = track_on(release, {track.recording_id}, track.title)
                if release is None or flag.staging_subfolder is None:
                    return NotFoundItem(flag.subject, "this Flag has no staged Release to file")
                genre = Decided(flag.top_genre or "", flag.genres, None)
                return await self._file_staged(s, flag, release, track, genre)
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
                # Nothing was decided for an override download: decide the genre now, with the
                # model's suggestion saved on the Flag.
                release, track = resolved
                decision = await _decide_genre(s, release, flag.genres)
                if isinstance(decision, Unclear):
                    top = (
                        _genre_mapping(s).top_level(flag.top_genre)
                        if s.config.auto_download and flag.top_genre
                        else None
                    )
                    if top is None:
                        then = _FileStagedWithGenre(flag.id, release, track)
                        return self._offer_genres(s, decision, then)
                    decision = decision.settle(top)
                return await self._file_resolved(s, flag, release, track, decision)
            case "missing-release":
                item = RequestItem(mbid=mbid) if mbid is not None else _request_item(flag)
                result = await self._request_one(s, item, s.config.auto_download)
                if not isinstance(result, Flagged | NotFoundItem | ItemError):
                    # Resolved in MusicBrainz: the normal request flow takes over.
                    s.store.delete_flag(flag.id)
                return result
            case "thin-genre":
                return await self._retry_thin_genre(s, flag)

    async def _retry_thin_genre(
        self, s: Services, flag: Flag
    ) -> Retagged | StillThin | NotFoundItem:
        """Fetch the votes again. No longer thin: the Flag clears and only the `genre` tag is
        rewritten, on the filed files and on any Download of the Release group still to be
        filed. The Top-level genre, and so the folder, stays."""
        if flag.release is None:
            return NotFoundItem(flag.subject, "this Flag has no Release to fetch the votes of")
        release = await s.musicbrainz.lookup_release(flag.release.id)
        if release is None:
            return NotFoundItem(flag.subject, "MusicBrainz no longer has this Release")
        if _is_thin(s, release):
            return StillThin(release, ThinGenre(flag.subject, flag.genres, flag.id))
        genres = _decide_from(s, GenreSources.of(release)).genres
        paths = await _no_longer_thin(s, flag.subject, genres)
        return Retagged(release, genres, paths)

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
        elif target := await soulseek_target(s.musicbrainz, found.groups[0], found.wanted):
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

    async def _file_resolved(
        self, s: Services, flag: Flag, release: Release, track: Track | None, genre: Decided
    ) -> FiledItem | FilingFailedItem | Flagged:
        """File an override download's staged folder, its genre decided now that its Release
        resolved: the thin-genre Flag is raised here, as when a Download is queued."""
        thin = _thin_genre(s, release, genre)
        if thin is not None:
            _raise_thin_genre(s, release, thin)
        return await self._file_staged(s, flag, release, track, genre)

    async def _file_staged(
        self, s: Services, flag: Flag, release: Release, track: Track | None, genre: Decided
    ) -> FiledItem | FilingFailedItem | Flagged:
        """Import a Flag's staged folder as `release`, under `genre`. Filing clears its
        blocking Flags; a weak match leaves (or turns it into) a weak-match Flag on the
        folder, which keeps the genre."""
        assert flag.staging_subfolder is not None
        folder = s.config.staging / flag.staging_subfolder
        async with self._filing:
            try:
                outcome = await s.filer.file(
                    ToFile(
                        release=release,
                        folder=folder,
                        top_genre=genre.top_genre,
                        genres=genre.genres,
                        track=track,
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
                        f"{e}. Not tried again: the undo left {stuck} in the Library; remove "
                        "them by hand, then re-request the Release",
                        e.leftovers,
                    )
                if flag.kind != "filing-failed":
                    return Flagged(
                        flag.subject, f"filing failed: {e}", RETRY_HINT, flag.id, flag.kind
                    )
                s.store.save_flag(replace(flag, reason=str(e)))
                return Flagged(flag.subject, str(e), FILING_RETRY_HINT, flag.id, flag.kind)
        match outcome:
            case Filed():
                s.store.delete_flag(flag.id)
                s.store.clear_blocking_flags(release.id, flag.staging_subfolder)
                notes = _filing_notes(outcome, s.config.download.quality)
                thin = _attach_to_thin_genre(s, release, outcome.paths)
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
                        top_genre=genre.top_genre,
                        genres=genre.genres,
                    )
                )
                return Flagged(flag.subject, outcome.reason, RETRY_HINT, weak.id, "weak-match")


def _genre_mapping(s: Services) -> GenreMapping:
    """The config's `[genres]` table, or the shipped one, plus the learned mappings, unless
    the learned-mappings file can't be read (check_setup reports it)."""
    table = s.config.genres if s.config.genres is not None else DEFAULT_TABLE
    try:
        learned = LearnedGenres.in_folder(s.config.data_folder).read()
    except LearnedGenresUnreadable:
        learned = {}
    return GenreMapping(table, learned)


def _decide_from(s: Services, sources: GenreSources) -> GenreDecision:
    return decide(sources, _genre_mapping(s), thin_votes=s.config.musicbrainz.thin_genre_votes)


async def _decide_genre(s: Services, release: Release, suggested: tuple[str, ...]) -> GenreDecision:
    """The source chain for `release`. The artist's genres are looked up only when the
    Release's own are thin; Discogs plugs in with the Discogs client."""
    sources = GenreSources(
        release_group=release.release_group_genres, release=release.genres, suggested=suggested
    )
    thin = sources.musicbrainz_thin(s.config.musicbrainz.thin_genre_votes)
    if thin and release.credit is not None and release.credit.artist_ids:
        artist = await s.musicbrainz.artist_genres(release.credit.artist_ids[0])
        sources = replace(sources, artist=artist)
    return _decide_from(s, sources)


def _is_thin(s: Services, release: Release) -> bool:
    """No MusicBrainz genre of `release` or its Release group has enough votes."""
    return GenreSources.of(release).musicbrainz_thin(s.config.musicbrainz.thin_genre_votes)


async def _no_longer_thin(
    s: Services, release_group_id: str, genres: tuple[str, ...]
) -> tuple[Path, ...]:
    """The Release group has enough votes now: its thin-genre Flag, if any, clears, and only
    the `genre` tag of its filed files is rewritten (a Download not yet filed is filed with
    `genres`). Returns the files retagged."""
    flag = s.store.thin_genre_flag(release_group_id)
    if flag is None:
        return ()
    paths = tuple(Path(p) for p in flag.library_paths)
    if paths:
        await s.filer.retag_genre(paths, genres)
    for d in s.store.downloads_of(release_group_id):
        s.store.save_download(replace(d, genres=genres))
    s.store.delete_flag(flag.id)
    return paths


def _thin_genre(s: Services, release: Release, genre: Decided) -> ThinGenre | None:
    """The thin-genre advisory for `release`: computed from MusicBrainz alone, whatever source
    filled the gap, unless the user accepted its Release group's genres with an override."""
    sources = GenreSources(release.release_group_genres, release.genres)
    if not sources.musicbrainz_thin(s.config.musicbrainz.thin_genre_votes):
        return None
    if any(o.release_group_id == release.release_group_id for o in s.store.genre_overrides()):
        return None
    return ThinGenre(release.release_group_id, genre.genres)


def _raise_thin_genre(s: Services, release: Release, thin: ThinGenre) -> ThinGenre:
    """Save the thin-genre Flag on the Release group, one for all its editions."""
    votes = s.config.musicbrainz.thin_genre_votes
    flag = s.store.raise_flag(
        Flag(
            id=new_id("fl"),
            kind="thin-genre",
            subject=thin.release_group_id,
            reason=f"No MusicBrainz genre of {release.display_name} has {votes} or more votes",
            raised_at=s.clock.now(),
            release=release,
            genres=thin.suggested,
        )
    )
    return replace(thin, flag_id=flag.id)


async def _override_genres(
    s: Services, ids: Sequence[str] | None, kind: PendingKind | None, every: bool
) -> list[tuple[str, PendingOutcome]]:
    """Accept the current genres of the Release groups named by `ids` (Release group MBIDs,
    or thin-genre Flag IDs), or of every thin-genre Flag's, with a genre override."""
    if sum((ids is not None, kind is not None, every)) != 1:
        raise InvalidArguments("name the Release groups by exactly one of ids, kind or all")
    if kind is not None and kind != "thin-genre":
        raise InvalidArguments("override_genre takes thin-genre Flags or Release group MBIDs")
    if ids is None:
        flags = [f for f in s.store.flags() if f.kind == "thin-genre"]
        named: list[tuple[str, str, Flag | None]] = [(f.id, f.subject, f) for f in flags]
    else:
        named = [_named_release_group(s, i) for i in dict.fromkeys(ids)]
    return [(i, await _override_genre(s, group, flag)) for i, group, flag in named]


def _named_release_group(s: Services, entry: str) -> tuple[str, str, Flag | None]:
    """`entry` as (entry, Release group MBID, its thin-genre Flag if any)."""
    flag = s.store.flag(entry)
    if flag is not None:
        if flag.kind != "thin-genre":
            raise InvalidArguments(
                f"only a thin-genre Flag or a Release group MBID takes a genre override, "
                f"not {entry}"
            )
        return entry, flag.subject, flag
    if not _MBID.match(entry):
        raise NotFound(f"no thin-genre Flag or Release group MBID {entry}")
    release_group_id = entry.lower()
    return entry, release_group_id, s.store.thin_genre_flag(release_group_id)


async def _override_genre(
    s: Services, release_group_id: str, flag: Flag | None
) -> GenreOverridden:
    """Accept the Release group's current genres as enough: any thin-genre Flag on it clears,
    and none is raised for its Releases again. No tags or folders change."""
    release = flag.release if flag is not None else None
    if release is None:
        releases = await s.musicbrainz.release_group_releases(release_group_id)
        if not releases:
            raise NotFound(f"MusicBrainz has no Release group {release_group_id}")
        release = releases[0]
    name = f"{release.artist} - {release.title}"
    s.store.save_genre_override(GenreOverride(release_group_id, name, s.clock.now()))
    if flag is not None:
        s.store.delete_flag(flag.id)
    return GenreOverridden(release_group_id, name)


def _remove_overrides(
    s: Services, ids: Sequence[str] | None, kind: PendingKind | None, every: bool
) -> list[tuple[str, PendingOutcome]]:
    """Remove the genre overrides of the Release groups `ids`, or all of them."""
    if sum((ids is not None, kind is not None, every)) != 1:
        raise InvalidArguments("name the overrides by exactly one of ids, kind or all")
    if kind is not None and kind != "genre-override":
        raise InvalidArguments("remove_override removes genre overrides only")
    saved = [o.release_group_id for o in s.store.genre_overrides()]
    if ids is not None:
        unknown = [i for i in ids if i not in saved]
        if unknown:
            raise NotFound(f"no genre override for Release group {', '.join(unknown)}")
        saved = list(dict.fromkeys(ids))
    for release_group_id in saved:
        s.store.delete_genre_override(release_group_id)
    return [(i, OverrideRemoved(i)) for i in saved]


def _thin_genre_flag(s: Services, release_group_id: str) -> Flag | None:
    return next(
        (f for f in s.store.flags() if f.kind == "thin-genre" and f.subject == release_group_id),
        None,
    )


def _attach_to_thin_genre(s: Services, release: Release, paths: Sequence[Path]) -> ThinGenre | None:
    """A Release was filed: its Library paths join its Release group's thin-genre Flag, if
    any, so a retry can rewrite their `genre` tag."""
    flag = _thin_genre_flag(s, release.release_group_id)
    if flag is None:
        return None
    added = tuple(dict.fromkeys((*flag.library_paths, *(str(p) for p in paths))))
    s.store.save_flag(replace(flag, library_paths=added))
    return ThinGenre(release.release_group_id, flag.genres, flag.id)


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
        genre=flag.top_genre,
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
        return QueueFailed(str(e))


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
            top_genre=d.top_genre,
            genres=d.genres,
        )
    )
    return _flagged_report(d, folder, kind, flag.id, detail)


def _flagged_report(
    d: Download, folder: Path, kind: FlagKind, flag_id: str, detail: str
) -> DownloadReport:
    return _settled(d, folder, "flagged", flag=kind, flag_id=flag_id, detail=detail)


def _settled(
    d: Download,
    folder: Path,
    state: DownloadState,
    *,
    library_paths: tuple[Path, ...] = (),
    notes: tuple[FilingNote, ...] = (),
    flag: FlagKind | None = None,
    flag_id: str | None = None,
    detail: str | None = None,
    thin_genre: ThinGenre | None = None,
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
    )


def _missing(folder: Path, names: Sequence[str]) -> list[str]:
    """Expected basenames not in `folder`. When two discs share a basename, slskd renames the
    later one (appending a number), so a name expected twice needs that many lookalikes."""
    present = [p.name for p in folder.iterdir() if p.is_file()] if folder.is_dir() else []
    missing: list[str] = []
    for name in dict.fromkeys(names):
        stem, dot, ext = name.rpartition(".")
        lookalikes = [
            p for p in present if p == name or (p.startswith(stem) and p.endswith(dot + ext))
        ]
        if name not in present or len(lookalikes) < names.count(name):
            missing.append(name)
    return missing


def _filing_notes(filed: Filed, accepted: Sequence[QualityTier]) -> tuple[FilingNote, ...]:
    """Every note the report of a filed Release carries."""
    notes: list[FilingNote] = []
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
    if _MBID.match(text):
        return text.lower()
    if match := _RELEASE_URL.match(text):
        return match.group(1).lower()
    return None


def _search_texts(release: Release, track: Track | None = None) -> list[str]:
    """A single Track is searched by its own title first, then like its Release."""
    texts = [plain(f"{release.artist} {track.title}")] if track else []
    texts.append(plain(f"{release.artist} {release.title}"))
    if release.year:
        texts.append(plain(f"{release.title} {release.year}"))
    return texts


def _listed(things: Sequence[str]) -> str:
    """ "a", "a and b", "a, b and c"."""
    return " and ".join(filter(None, [", ".join(things[:-1]), things[-1]]))


def _question(release: Release, track: Track | None = None) -> str:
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
