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
    RankingPrefs,
    Release,
    ReleaseGroup,
    TransferPhase,
    TransferStatus,
    remote_basename,
)
from slskd_mcp.errors import AuthRejected, FilingFailed, NotFound, ServiceUnavailable
from slskd_mcp.filing import Filed, ToFile, WeakMatch
from slskd_mcp.flow._results import (
    CandidateChoice,
    ChoiceExpired,
    ChooseOutcome,
    DownloadReport,
    DownloadState,
    FileFailure,
    FilingNote,
    FlagKind,
    ItemError,
    ItemResult,
    NeedsChoice,
    NotFoundItem,
    Queued,
    QueueFailed,
    RequestItem,
    Unavailable,
)
from slskd_mcp.flow._services import Services
from slskd_mcp.ids import new_id
from slskd_mcp.ranking import rank, unaccepted_tier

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


@dataclass(frozen=True)
class _PendingChoice:
    offer_id: str
    """Choices offered together; choosing one withdraws the rest."""
    candidate: Candidate
    expires_at: float


class Flow:
    """Holds the in-memory choices and Downloads; they survive a rebuild of Services."""

    def __init__(self, services: Callable[[], Services]) -> None:
        self._services = services
        self._choices: dict[str, _PendingChoice] = {}
        self._downloads: dict[str, Download] = {}
        self._filing = anyio.Lock()
        self._retrying = anyio.Lock()
        self._settled_reports: dict[str, DownloadReport] = {}
        """The final report of each Download no longer followed, for a call that overlapped
        the one that settled it. Until state.db, kept for the life of the process."""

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
                results.append(ItemError(item.mbid, e.service, str(e)))
        return results

    async def _request_one(self, s: Services, item: RequestItem, auto: bool) -> ItemResult:
        # 1. Resolve
        mbid = _parse_release_id(item.mbid)
        if mbid is None:
            return NotFoundItem(item.mbid, "not a MusicBrainz Release ID or release URL")
        release = await s.musicbrainz.lookup_release(mbid)
        if release is None:
            return NotFoundItem(item.mbid, "MusicBrainz has no Release with this ID")
        # A Release MBID names an edition, so it must match exactly: no other edition is
        # ranked, and the Release group's editions aren't browsed.
        group = ReleaseGroup(release.release_group_id, release.title, release.artist, (release,))

        # 4. Search and 5. Rank
        prefs = RankingPrefs(
            quality=s.config.download.quality,
            duration_tolerance_s=s.config.download.duration_tolerance,
            exact_edition=True,
        )
        searched: list[str] = []
        candidates: tuple[Candidate, ...] = ()
        near_miss = None
        for text in _search_texts(release):
            searched.append(text)
            responses = await s.slskd.search(text)
            ranking = await rank(group, release.id, responses, prefs, s.slskd.list_folder)
            candidates = ranking.candidates
            near_miss = near_miss or ranking.near_miss
            if candidates:
                break
        if not candidates:
            return Unavailable(release, near_miss, tuple(searched))

        # 6. Confirm, or queue the top Candidate
        if auto:
            return await self._queue(s, candidates[0])
        shortlist = candidates[: s.config.download.shortlist_size]
        return NeedsChoice(release, _question(release), self._offer(s, shortlist))

    def _offer(self, s: Services, candidates: Sequence[Candidate]) -> tuple[CandidateChoice, ...]:
        self._drop_expired(s)
        offer_id = new_id("c")
        expires_at = s.clock.monotonic() + CHOICE_TTL
        offered: list[CandidateChoice] = []
        for i, candidate in enumerate(candidates):
            choice_id = new_id("c")
            self._choices[choice_id] = _PendingChoice(offer_id, candidate, expires_at)
            offered.append(CandidateChoice(choice_id, candidate, recommended=i == 0))
        return tuple(offered)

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
        return await self._queue(s, pending.candidate)

    # --- 7. Queue ------------------------------------------------------------------

    async def _queue(self, s: Services, candidate: Candidate) -> Queued | QueueFailed:
        release = candidate.release
        subfolder = self._staging_subfolder(s, release)
        try:
            batch = await s.slskd.queue_batch(
                candidate.username,
                candidate.files,
                destination=f"{s.config.paths.staging_subdir}/{subfolder}",
                external_id=release.id,
            )
        except NotFound as e:
            return QueueFailed(str(e))
        download = Download(
            id=new_id("dl"),
            batch_id=batch.batch_id,
            release=release,
            candidate=candidate,
            staging_subfolder=subfolder,
            enqueue_failures=batch.failures,
            queued_at=s.clock.now(),
            top_genre=PLACEHOLDER_TOP_GENRE,
        )
        self._downloads[download.id] = download
        return Queued(download)

    def _staging_subfolder(self, s: Services, release: Release) -> str:
        base = _safe_folder_name(release.display_name)
        taken = {d.staging_subfolder for d in self._downloads.values()}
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
        if download_ids is None:
            downloads = list(self._downloads.values())
        else:
            unknown = [i for i in download_ids if i not in self._downloads]
            if unknown:
                raise NotFound(f"no Download with ID {', '.join(unknown)}")
            downloads = [self._downloads[i] for i in download_ids]

        deadline = s.clock.monotonic() + min(max(wait_seconds, 0), MAX_WAIT)
        while True:
            # A retry replaces a Download with one following the new batch.
            downloads = [self._downloads.get(d.id, d) for d in downloads]
            reports = [await self._report(s, d) for d in downloads]
            settled = any(r.state not in ("in_progress", "retrying") for r in reports)
            remaining = deadline - s.clock.monotonic()
            if settled or remaining <= 0 or not downloads:
                return reports
            await s.clock.sleep(min(POLL_INTERVAL, remaining))

    async def _report(self, s: Services, d: Download) -> DownloadReport:
        folder = s.config.staging / d.staging_subfolder
        transfers = await s.slskd.batch_status(d.batch_id)
        if transfers is None:
            failure = FileFailure("*", "slskd no longer knows this batch")
            return DownloadReport(
                d, "failed", percent=0.0, speed=0.0, path=folder, failures=(failure,)
            )

        batch = transfers
        transfers = [*d.arrived, *batch]
        total = sum(t.size for t in transfers) or 1
        done = sum(t.bytes_transferred for t in transfers)
        percent = round(100 * done / total, 1)
        speed = sum(t.average_speed for t in transfers if t.is_in_progress)
        if not all(t.is_completed for t in batch):
            underway: DownloadState = "retrying" if d.retries else "in_progress"
            return DownloadReport(d, underway, percent=percent, speed=speed, path=folder)

        failed = [t for t in batch if not t.is_succeeded]
        failures = [
            FileFailure(remote_basename(f.filename), f"not queued: {f.message}")
            for f in d.enqueue_failures
        ]
        failures += [_transfer_failure(t) for t in failed]
        if (
            failed
            and not d.enqueue_failures
            and all(_retryable(t) for t in failed)
            and d.retries < s.config.download.retry_failed_files
        ):
            retried = await self._retry(s, d, batch)
            if retried is not None:
                return DownloadReport(
                    retried,
                    "retrying",
                    percent=percent,
                    speed=0.0,
                    path=folder,
                    failures=tuple(failures),
                )
        if not failures:
            failures = await self._missing_from_staging(s, folder, transfers)
        if failures:
            return DownloadReport(
                d, "failed", percent=percent, speed=0.0, path=folder, failures=tuple(failures)
            )
        return await self._file(s, d, folder)

    # --- Failures, step 1: retry from the same Candidate -------------------------

    async def _retry(
        self, s: Services, d: Download, batch: Sequence[TransferStatus]
    ) -> Download | None:
        """Re-queue the failed files of `d`'s latest batch, keeping the ones that arrived.

        slskd has no retry endpoint, so the same filenames and sizes are posted again as a new
        batch into the same folder. Returns the Download now followed, or None when the uploader
        can't be reached; the retry is used up either way. Overlapping checks retry it once.
        """
        async with self._retrying:
            current = self._downloads.get(d.id)
            if current is not d:  # an overlapping check got here first
                return current if current and current.batch_id != d.batch_id else None
            failed = {t.filename for t in batch if not t.is_succeeded}
            files = [f for f in d.candidate.files if f.filename in failed]
            try:
                queued = await s.slskd.queue_batch(
                    d.candidate.username,
                    files,
                    destination=f"{s.config.paths.staging_subdir}/{d.staging_subfolder}",
                    external_id=d.release.id,
                )
            except NotFound:
                self._downloads[d.id] = replace(d, retries=d.retries + 1)
                return None
            retried = replace(
                d,
                batch_id=queued.batch_id,
                enqueue_failures=queued.failures,
                retries=d.retries + 1,
                arrived=(*d.arrived, *(t for t in batch if t.is_succeeded)),
            )
            self._downloads[d.id] = retried
            return retried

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
            if d.id not in self._downloads:
                self._settled_reports[d.id] = report
            return report

    async def _file_unlocked(self, s: Services, d: Download, folder: Path) -> DownloadReport:
        try:
            outcome = await s.filer.file(
                ToFile(release=d.release, folder=folder, top_genre=d.top_genre, genres=d.genres)
            )
        except FilingFailed as e:
            if not e.leftovers:
                return _settled(d, folder, "filing_failed", detail=str(e))
            # Filing again would collide with the leftovers. Until state.db, the Download is
            # reported once, like a weak match; its files are still in Staging.
            del self._downloads[d.id]
            stuck = ", ".join(str(p) for p in e.leftovers)
            return _settled(
                d,
                folder,
                "filing_failed",
                detail=f"{e}. Not tried again: the undo left {stuck} in the Library; "
                "remove them by hand, then re-request the Release",
            )
        # Saving a weak match as a Flag comes with state.db; until then it is reported once.
        del self._downloads[d.id]
        match outcome:
            case WeakMatch():
                return _settled(d, folder, "flagged", flag="weak-match", detail=outcome.reason)
            case Filed():
                notes = _filing_notes(outcome, s.config.download.quality)
                return _settled(d, folder, "filed", library_paths=outcome.paths, notes=notes)

    async def _missing_from_staging(
        self, s: Services, folder: Path, transfers: Sequence[TransferStatus]
    ) -> list[FileFailure]:
        names = [remote_basename(t.filename) for t in transfers]
        missing = _missing(folder, names)
        for delay in STAGING_RECHECKS:
            if not missing:
                break
            await s.clock.sleep(delay)
            missing = _missing(folder, names)
        return [
            FileFailure(n, "slskd reports it done, but it's not in the Staging folder")
            for n in missing
        ]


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


def _search_texts(release: Release) -> list[str]:
    texts = [_plain(f"{release.artist} {release.title}")]
    if release.year:
        texts.append(_plain(f"{release.title} {release.year}"))
    return texts


def _plain(text: str) -> str:
    """Search text with punctuation removed."""
    return " ".join(re.sub(r"[^\w\s]", " ", text).split())


def _question(release: Release) -> str:
    return f"Which Soulseek folder should be downloaded for {release.display_name}?"


def _safe_folder_name(name: str) -> str:
    return _UNSAFE_PATH_CHARS.sub("_", name).strip(" .") or "Release"


_RETRYABLE = frozenset({TransferPhase.ERRORED, TransferPhase.TIMED_OUT})


def _retryable(t: TransferStatus) -> bool:
    """Errored, TimedOut, and a rejection only because the uploader's queue was full."""
    return t.phase in _RETRYABLE or (t.phase is TransferPhase.REJECTED and t.queue_full)


def _transfer_failure(t: TransferStatus) -> FileFailure:
    reason = t.phase.value.replace("_", " ") + (f": {t.exception}" if t.exception else "")
    return FileFailure(remote_basename(t.filename), reason)
