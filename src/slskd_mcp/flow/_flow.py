"""The request → choose → download workflow, step by step."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path

import anyio

from slskd_mcp.domain import (
    Candidate,
    Download,
    QualityTier,
    QueuedBatch,
    RankingPrefs,
    Release,
    ReleaseGroup,
    ReleaseGroupSummary,
    SharedFile,
    Track,
    TransferStatus,
    remote_basename,
)
from slskd_mcp.errors import AuthRejected, FilingFailed, NotFound, ServiceUnavailable
from slskd_mcp.filing import Filed, ToFile, WeakMatch
from slskd_mcp.flow._resolve import (
    Wanted,
    find_release_groups,
    find_track,
    soulseek_target,
    track_on,
)
from slskd_mcp.flow._results import (
    UNDERWAY,
    CandidateChoice,
    ChoiceExpired,
    ChooseOutcome,
    ChoseTogether,
    DownloadReport,
    DownloadState,
    FileFailure,
    FilingNote,
    Flagged,
    FlagKind,
    ItemError,
    ItemResult,
    NeedsChoice,
    NeedsReleaseGroupChoice,
    NotFoundItem,
    Queued,
    QueueFailed,
    ReleaseGroupChoice,
    RequestItem,
    Unavailable,
)
from slskd_mcp.flow._services import Services
from slskd_mcp.flow._text import plain
from slskd_mcp.ids import new_id
from slskd_mcp.ranking import rank, track_file, unaccepted_tier

PLACEHOLDER_TOP_GENRE = "Unsorted"
"""Every Download's Top-level genre until genres are decided (#45); see docs/spec/filing.md."""
CHOICE_TTL = 30 * 60.0
MAX_WAIT = 30.0
POLL_INTERVAL = 2.0
STAGING_RECHECKS = (0.5, 1.0, 2.0)
"""slskd marks a transfer Succeeded slightly before it moves the file; look again briefly."""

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


@dataclass(frozen=True)
class _Requeued:
    """The failed files are queued again; `download` now follows the new batch."""

    download: Download


@dataclass(frozen=True)
class _UploaderUnreachable:
    """The failed files couldn't be queued again; the retry is used up."""


@dataclass(frozen=True)
class _QueueCandidate:
    candidate: Candidate
    track: Track | None


@dataclass(frozen=True)
class _ContinueWithGroup:
    release_group: ReleaseGroupSummary
    wanted: Wanted
    auto: bool


@dataclass(frozen=True)
class _ChooseEach:
    """Make each of these choices that is still open."""

    choice_ids: tuple[str, ...]


@dataclass(frozen=True)
class _PendingChoice:
    offer_id: str
    """Choices offered together; choosing one withdraws the rest."""
    on_choose: _QueueCandidate | _ContinueWithGroup | _ChooseEach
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
        if item.mbid:
            return await self._request_by_mbid(s, item.mbid, auto)
        wanted = Wanted(item.describe(), item.terms)
        if not (item.release or item.track or item.query):
            return NotFoundItem(wanted.input, "name a release, a track or a free-text query")

        # 1. Resolve
        find = find_track if item.track else find_release_groups
        found = await find(s.musicbrainz, wanted)
        groups, wanted = found.groups, found.wanted
        if not groups:
            # Saving it as a Flag, and the Discogs check, come later.
            return Flagged(
                wanted.input,
                f"MusicBrainz has no official Release matching this, after {_listed(found.tried)}",
                MISSING_HINT,
            )
        if len(groups) > 1 or found.close:
            question = (
                f"MusicBrainz has nothing named exactly {wanted.input}. Did you mean one of these?"
                if found.close
                else f"Which of these did you mean by {wanted.input}?"
            )
            return NeedsReleaseGroupChoice(
                wanted.input, question, self._offer_groups(s, groups, wanted, auto)
            )
        return await self._with_release_group(s, groups[0], wanted, auto)

    async def _request_by_mbid(self, s: Services, text: str, auto: bool) -> ItemResult:
        mbid = _parse_release_id(text)
        if mbid is None:
            return NotFoundItem(text, "not a MusicBrainz Release ID or release URL")
        release = await s.musicbrainz.lookup_release(mbid)
        if release is None:
            return NotFoundItem(text, "MusicBrainz has no Release with this ID")
        # A Release MBID names an edition, so it must match exactly: no other edition is
        # ranked, and the Release group's editions aren't browsed.
        group = ReleaseGroup(release.release_group_id, release.title, release.artist, (release,))
        return await self._find_on_soulseek(s, group, release, None, auto, exact_edition=True)

    async def _with_release_group(
        self, s: Services, summary: ReleaseGroupSummary, wanted: Wanted, auto: bool
    ) -> ItemResult:
        found = await soulseek_target(s.musicbrainz, summary, wanted)
        if found is None:
            what = "with this Track " if wanted.terms.track else ""
            return NotFoundItem(
                wanted.input,
                f"MusicBrainz lists no Release {what}in {summary.artist} - {summary.title}",
            )
        return await self._find_on_soulseek(
            s, found.group, found.release, found.track, auto, exact_edition=False
        )

    async def _find_on_soulseek(
        self,
        s: Services,
        group: ReleaseGroup,
        release: Release,
        track: Track | None,
        auto: bool,
        *,
        exact_edition: bool,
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
            return Unavailable(release, near_miss, tuple(searched), track)

        # 6. Confirm, or queue the top Candidate
        if auto:
            return await self._queue(s, candidates[0], track)
        shortlist = candidates[: s.config.download.shortlist_size]
        held = self._hold(s, [_QueueCandidate(c, track) for c in shortlist])
        choices = tuple(
            CandidateChoice(choice_id, c, recommended=i == 0)
            for i, (choice_id, c) in enumerate(zip(held, shortlist, strict=True))
        )
        return NeedsChoice(release, _question(release, track), choices, track)

    def _offer_groups(
        self,
        s: Services,
        groups: Sequence[ReleaseGroupSummary],
        wanted: Wanted,
        auto: bool,
    ) -> tuple[ReleaseGroupChoice, ...]:
        held = self._hold(s, [_ContinueWithGroup(g, wanted, auto) for g in groups])
        return tuple(ReleaseGroupChoice(c, g) for c, g in zip(held, groups, strict=True))

    def offer_together(self, choice_ids: Sequence[str]) -> str:
        """One choice that makes each of `choice_ids` still open when it is chosen: the
        combined table's "confirm all". A row swapped first (another choice of its set made)
        is left as chosen."""
        [choice_id] = self._hold(self._services(), [_ChooseEach(tuple(choice_ids))])
        return choice_id

    def _hold(
        self,
        s: Services,
        options: Sequence[_QueueCandidate | _ContinueWithGroup | _ChooseEach],
    ) -> list[str]:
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
        s = self._services()
        self._drop_expired(s)
        pending = self._choices.get(choice_id)
        if pending is None:
            return ChoiceExpired(choice_id)
        for sibling in [c for c, p in self._choices.items() if p.offer_id == pending.offer_id]:
            del self._choices[sibling]
        match pending.on_choose:
            case _QueueCandidate(candidate, track):
                return await self._queue(s, candidate, track)
            case _ContinueWithGroup(group, wanted, auto):
                return await self._with_release_group(s, group, wanted, auto)
            case _ChooseEach(choice_ids):
                return await self._choose_each(choice_id, choice_ids)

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
        self, s: Services, candidate: Candidate, track: Track | None = None
    ) -> Queued | QueueFailed:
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
            top_genre=PLACEHOLDER_TOP_GENRE,
            track=track,
        )
        s.store.save_download(download)
        return Queued(download)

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
        return await self._file(s, d, folder)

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
                return _settled(d, folder, "filing_failed", detail=str(e))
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
        # Its record is deleted once filed. Saving a weak match as a Flag comes with the Flag
        # table (#44); until then it is reported once.
        s.store.delete_download(d.id)
        match outcome:
            case WeakMatch():
                return _settled(d, folder, "flagged", flag="weak-match", detail=outcome.reason)
            case Filed():
                notes = _filing_notes(outcome, s.config.download.quality)
                return _settled(d, folder, "filed", library_paths=outcome.paths, notes=notes)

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


def _settled(
    d: Download,
    folder: Path,
    state: DownloadState,
    *,
    library_paths: tuple[Path, ...] = (),
    notes: tuple[FilingNote, ...] = (),
    flag: FlagKind | None = None,
    detail: str | None = None,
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
        detail=detail,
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
