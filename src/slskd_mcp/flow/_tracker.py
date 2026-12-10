"""The Download lifecycle: everything that happens to a queued Download until it settles.

`Flow` delegates `check_downloads`, `poll_once`, `run_poller` and `manage_download` here, and
queues new Downloads itself (calling `wake()`). The tracker is the one writer of the lifecycle
fields on a Download record (`duplicate_of`, `awaiting_fallback`, `retries`, `filing_attempts`,
`progress_bytes`, `progress_at`, `genres`); `Flow` keeps the choice store and the fallback
shortlists, reached through the `find_fallback` and `forget_fallback` callables.

A Download settles through `_settle`: the record is deleted, the fallback offer forgotten, the
report kept in the 24-hour cache of final reports (so a caller can read it again by ID), and —
when the poller produced it — buffered once for the next `check_downloads`. Held outcomes (a
Duplicate, waiting for a Fallback choice, a filing still below the attempt limit, a terminal
failure) do not settle: their records stay, and their reports are re-derived on every check.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

import anyio

from slskd_mcp.domain import (
    Candidate,
    Download,
    Duplicate,
    Flag,
    FlagKind,
    QueuedBatch,
    SharedFile,
    TransferStatus,
    remote_basename,
)
from slskd_mcp.errors import InvalidArguments, NotFound
from slskd_mcp.flow._filing import (
    Failed,
    Filed,
    FilingOutcome,
    HeldDuplicate,
    StagedFiling,
    WeakMatch,
    file_staged,
)
from slskd_mcp.flow._results import (
    UNDERWAY,
    Cancelled,
    Discarded,
    DownloadAction,
    DownloadReport,
    DownloadState,
    FileFailure,
    FilingNote,
    ItemResult,
    ManageAction,
    ManageDownloadOutcome,
    NeedsChoice,
    Queued,
    QueueFailed,
    Stall,
    ThinGenre,
    UnavailableItem,
)
from slskd_mcp.flow._services import Services
from slskd_mcp.flow._staging import remove_staging_dir, staging_dir_exists, staging_leftover_notes
from slskd_mcp.ids import new_id

_log = logging.getLogger(__name__)

_FINAL_REPORT_TTL = 24 * 60 * 60.0
_FINAL_REPORT_MAX = 200
_MAX_WAIT = 30.0
_POLL_INTERVAL = 2.0
_POLLER_FAST_INTERVAL = 5.0
_POLLER_FAST_WINDOW = 30.0
_POLLER_SLOW_INTERVAL = 20.0
_STAGING_RECHECKS = (0.5, 1.0, 2.0)
"""slskd marks a transfer Succeeded slightly before it moves the file; look again briefly."""
FILING_ATTEMPTS = 3
"""Failed filings in a row before a Download is held in Staging under a filing-failed Flag."""
_BACKGROUND_OUTCOME_STATES: frozenset[DownloadState] = frozenset(
    {"duplicate", "awaiting_fallback"}
)
"""Held outcomes to buffer from the poller: their records stay, so `_settle` never buffers them
(the settled `filed`/`flagged`/`unavailable` outcomes are buffered there already)."""

_Source = Literal["caller", "poller"]
"""Where a report came from; only the poller's outcomes are buffered for `check_downloads`."""
_NextStep = Literal[
    "lost_batch", "underway", "retry", "terminal_failure", "fallback", "hold_unchecked", "file"
]
FindFallback = Callable[[Download, bool], Awaitable[ItemResult]]
ForgetFallback = Callable[[str], None]


@dataclass(frozen=True)
class _FinalReport:
    report: DownloadReport
    expires_at: float


@dataclass(frozen=True)
class _Requeued:
    """The failed files are queued again; `download` now follows the new batch."""

    download: Download


@dataclass(frozen=True)
class _UploaderUnreachable:
    """The failed files couldn't be queued again; the retry is used up."""


def _next_step(
    download: Download,
    latest: Sequence[TransferStatus] | None,
    *,
    retry_failed_files: int,
    unmoved: bool,
) -> _NextStep:
    """What to do next for `download`, from its batch status and the configuration alone.

    Pure, so the decision order has one home. `unmoved` is whether any succeeded file is
    missing from Staging, which only the caller can resolve (it needs the filesystem), and
    only for a completed batch. A held Duplicate and a Download awaiting a Fallback choice
    never reach here: the caller reports those from the record, without asking slskd.
    """
    if latest is None:
        return "lost_batch"
    if not all(t.is_completed for t in latest):
        return "underway"
    failed = [t for t in latest if not t.is_succeeded]
    if (
        failed
        and not download.enqueue_failures
        and not unmoved
        and all(t.is_retryable for t in failed)
        and download.retries < retry_failed_files
    ):
        return "retry"
    failures = bool(failed or download.enqueue_failures or unmoved)
    if failures and (unmoved or download.missing_flag_id is not None):
        # A file slskd never moved into Staging fails again from any uploader, and an
        # override download has no MusicBrainz Release to rank another Candidate by: no
        # fallback.
        return "terminal_failure"
    if failures:
        return "fallback"
    if download.missing_flag_id is not None:
        return "hold_unchecked"
    return "file"


class DownloadTracker:
    """Owns everything that happens to a queued Download until it settles: slskd status,
    progress, stall, retry from the same Candidate, the decision to fall back or to file, and
    the held states. Built once by `Flow` with the same `services` callable, so its in-memory
    state (locks and report caches included) survives a rebuild of `Services`."""

    def __init__(
        self,
        services: Callable[[], Services],
        *,
        find_fallback: FindFallback,
        forget_fallback: ForgetFallback,
    ) -> None:
        self._services = services
        self._find_fallback = find_fallback
        self._forget_fallback = forget_fallback
        self._filing_lock = anyio.Lock()
        """Beets files one Release at a time for the whole process, across Downloads and
        Flag retries alike."""
        self._final_reports: dict[str, _FinalReport] = {}
        """Recent final reports of Downloads no longer in state.db, retained for 24 hours
        (capped at 200 entries) so overlapping checks and retries after a timeout still see
        the settled outcome."""
        self._staging_rechecked: set[str] = set()
        """Batch IDs that have already gone through the sleeping _STAGING_RECHECKS loop.
        Later checks still inspect Staging once without sleeping, so a slow move recovers."""
        self._download_locks: dict[str, asyncio.Lock] = {}
        """Per-Download locks serializing the background poller, check_downloads, and
        manage_download. An entry is removed once its Download's record is gone, so the map
        does not grow with every Download."""
        self._background_outcomes: dict[str, DownloadReport] = {}
        """One-time buffer of outcomes produced by the background poller, drained on the next
        check_downloads."""
        self._wake = asyncio.Event()
        """Wakes the background poller when a Download is queued."""

    # --- Locks ---------------------------------------------------------------------

    @asynccontextmanager
    async def _locked(self, download_id: str) -> AsyncGenerator[None, None]:
        """Hold `download_id`'s lock, then drop its entry if the record is gone.

        The entry is removed here rather than in `_settle`, in the same synchronous stretch
        that releases the lock: a concurrent caller can never create a second lock for the
        Download while the first holder is still running.
        """
        lock = self._download_locks.get(download_id)
        if lock is None:
            lock = asyncio.Lock()
            self._download_locks[download_id] = lock
        try:
            async with lock:
                yield
        finally:
            self._forget_lock_if_settled(download_id)

    def _forget_lock_if_settled(self, download_id: str) -> None:
        with suppress(Exception):
            if self._services().store.download(download_id) is None:
                self._download_locks.pop(download_id, None)

    def _forget_lock(self, download_id: str) -> None:
        """Drop the lock entry when nobody holds it; a holder's `_locked` exit drops it."""
        lock = self._download_locks.get(download_id)
        if lock is None or not lock.locked():
            self._download_locks.pop(download_id, None)

    # --- Final reports ---------------------------------------------------------------

    def _drop_expired_final(self, s: Services) -> None:
        now = s.clock.monotonic()
        for download_id in [k for k, v in self._final_reports.items() if v.expires_at <= now]:
            del self._final_reports[download_id]

    def _final_report(self, s: Services, download_id: str) -> DownloadReport | None:
        self._drop_expired_final(s)
        entry = self._final_reports.get(download_id)
        return entry.report if entry is not None else None

    def _remember_final(self, s: Services, download_id: str, report: DownloadReport) -> None:
        self._drop_expired_final(s)
        self._final_reports.pop(download_id, None)
        while len(self._final_reports) >= _FINAL_REPORT_MAX:
            del self._final_reports[next(iter(self._final_reports))]
        self._final_reports[download_id] = _FinalReport(
            report, s.clock.monotonic() + _FINAL_REPORT_TTL
        )

    def _settle(
        self, s: Services, download: Download, report: DownloadReport, source: _Source
    ) -> None:
        """The one end of a Download's lifecycle: delete its record, forget its fallback
        offer, keep the final report readable by ID for 24 hours, and — for a poller outcome
        — buffer it to be shown once. Deleting is idempotent: a fallback already dropped the
        record it replaced. The lock entry goes with the record (see `_locked`)."""
        s.store.delete_download(download.id)
        self._forget_fallback(download.id)
        self._staging_rechecked.discard(download.batch_id)
        self._remember_final(s, download.id, report)
        if source == "poller":
            self._background_outcomes[report.download.id] = report
        self._forget_lock(download.id)

    def drop_download(self, s: Services, download_id: str) -> tuple[Path | None, Path | None]:
        """Delete a Download's record and, if no other active Download or Flag shares its
        Staging folder, best-effort remove that folder and prune empty ancestors. Returns
        `(deleted, leftover)`. For a replaced Download (a fallback queued, or the Release
        marked Unavailable) and for a user cancel or discard; unlike `_settle` it removes
        the folder."""
        d = s.store.download(download_id)
        self._forget_fallback(download_id)
        if d is None:
            return None, None
        self._staging_rechecked.discard(d.batch_id)
        s.store.delete_download(download_id)
        self._forget_lock(download_id)
        if s.store.staging_subfolder_in_use(d.staging_subfolder):
            return None, None
        return remove_staging_dir(
            s.config.staging / d.staging_subfolder, staging_root=s.config.staging
        )

    def update_genres(self, s: Services, download_id: str, genres: tuple[str, ...]) -> None:
        """Rewrite a Download's `genres` (the thin-genre shapes route here). Only the
        `genres` field of the current record changes, so a retry made meanwhile is kept."""
        d = s.store.download(download_id)
        if d is not None:
            s.store.save_download(replace(d, genres=genres))

    def wake(self) -> None:
        """A Download was queued: wake the background poller."""
        self._wake.set()

    # --- check ---------------------------------------------------------------------

    async def check(
        self, ids: Sequence[str] | None = None, wait: float = 0
    ) -> list[DownloadReport]:
        s = self._services()
        retained: dict[str, DownloadReport] = {}
        if ids is None:
            downloads = s.store.downloads()
        else:
            downloads: list[Download] = []
            unknown: list[str] = []
            for i in ids:
                if (d := s.store.download(i)) is not None:
                    downloads.append(d)
                elif (cached := self._final_report(s, i)) is not None:
                    retained[i] = cached
                elif (buffered := self._background_outcomes.get(i)) is not None:
                    retained[i] = buffered
                else:
                    unknown.append(i)
            if unknown:
                raise NotFound(f"no Download with ID {', '.join(unknown)}")

        deadline = s.clock.monotonic() + min(max(wait, 0), _MAX_WAIT)
        while True:
            # A retry replaces a Download with one following the new batch.
            downloads = [s.store.download(d.id) or d for d in downloads]
            live_reports = {d.id: await self._report(s, d, "caller") for d in downloads}
            for outcome in self._take_background(ids):
                did = outcome.download.id
                if did in live_reports:
                    live = live_reports[did]
                    if outcome.replaces is not None and live.replaces is None:
                        live_reports[did] = replace(
                            live,
                            replaces=outcome.replaces,
                            failures=live.failures or outcome.failures,
                        )
                elif ids is None:
                    live_reports[did] = outcome
                elif did not in retained:
                    retained[did] = outcome
            if ids is None:
                reports = list(live_reports.values())
            else:
                reports = [live_reports[i] if i in live_reports else retained[i] for i in ids]
            settled = any(r.state not in UNDERWAY for r in reports)
            remaining = deadline - s.clock.monotonic()
            if settled or remaining <= 0 or not downloads:
                return reports
            # A fallback queued under auto_download is followed in place of the failed one.
            downloads = [r.download for r in live_reports.values()]
            await s.clock.sleep(min(_POLL_INTERVAL, remaining))

    def _take_background(self, ids: Sequence[str] | None) -> list[DownloadReport]:
        """The buffered poller outcomes to merge now: all of them untargeted, or only the
        requested Downloads' when targeted. Each is shown once."""
        if ids is None:
            buffered = list(self._background_outcomes.values())
            self._background_outcomes.clear()
            return buffered
        taken: list[DownloadReport] = []
        for i in ids:
            if (outcome := self._background_outcomes.pop(i, None)) is not None:
                taken.append(outcome)
        return taken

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
        return _POLLER_FAST_INTERVAL if age < _POLLER_FAST_WINDOW else _POLLER_SLOW_INTERVAL

    async def poll_once(self) -> list[DownloadReport]:
        """Run one background poll pass over all active Downloads, buffering any outcomes."""
        s = self._services()
        reports: list[DownloadReport] = []
        for d in self._pollable_downloads(s):
            async with self._locked(d.id):
                current = s.store.download(d.id)
                if current is None or current.duplicate_of or current.awaiting_fallback:
                    continue
                report = await self._report_unlocked(s, current, "poller")
            reports.append(report)
            # A settled outcome was already buffered by `_settle`, keyed by this Download, so
            # never overwrite it here; buffer only the non-settled outcomes `_settle` does not
            # reach: a queued fallback (`replaces`) and the held Duplicate / awaiting-fallback
            # states, whose records (and locks) stay.
            if report.download.id not in self._background_outcomes and (
                report.replaces is not None or report.state in _BACKGROUND_OUTCOME_STATES
            ):
                self._background_outcomes[report.download.id] = report
        return reports

    async def run_poller(self) -> None:
        """In-process background poller: sleeps on an Event when idle (zero CPU, zero HTTP),
        and polls active Downloads at 5s for the first 30s after queueing then 20s."""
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

    # --- The decision: report one Download ---------------------------------------------

    async def _report(self, s: Services, d: Download, source: _Source) -> DownloadReport:
        async with self._locked(d.id):
            if (final := self._final_report(s, d.id)) is not None:
                return final
            current = s.store.download(d.id)
            if current is None:
                return _settled(d, s.config.staging / d.staging_subfolder, "failed")
            return await self._report_unlocked(s, current, source)

    async def _report_unlocked(self, s: Services, d: Download, source: _Source) -> DownloadReport:
        folder = s.config.staging / d.staging_subfolder
        if d.duplicate_of:
            return _duplicate_report(d, folder)
        if d.awaiting_fallback:
            return await self._fall_back(s, d, folder, (), source)
        latest = await s.slskd.batch_status(d.batch_id)
        percent = 0.0
        speed = 0.0
        failures: list[FileFailure] = []
        unmoved: list[FileFailure] = []
        if latest is not None:
            every_file = [*d.arrived, *latest]
            total = sum(t.size for t in every_file) or 1
            done = sum(t.bytes_transferred for t in every_file)
            percent = round(100 * done / total, 1)
            speed = sum(t.average_speed for t in every_file if t.is_in_progress)
            if all(t.is_completed for t in latest):
                failures = [
                    FileFailure(remote_basename(f.filename), f"not queued: {f.message}")
                    for f in d.enqueue_failures
                ]
                failures += [_transfer_failure(t) for t in latest if not t.is_succeeded]
                succeeded = [*d.arrived, *(t for t in latest if t.is_succeeded)]
                recheck = d.batch_id not in self._staging_rechecked
                unmoved = await self._missing_from_staging(s, folder, succeeded, recheck=recheck)
                if unmoved:
                    self._staging_rechecked.add(d.batch_id)
                else:
                    self._staging_rechecked.discard(d.batch_id)
                failures += unmoved
        step = _next_step(
            d,
            latest,
            retry_failed_files=s.config.download.retry_failed_files,
            unmoved=bool(unmoved),
        )
        if step == "lost_batch":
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
        if step == "underway":
            assert latest is not None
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
        if step == "retry":
            assert latest is not None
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
            # The retry is used up: what failed is a failure like any other.
            step = "terminal_failure" if d.missing_flag_id is not None else "fallback"
        if step == "terminal_failure":
            # A file slskd never moved into Staging fails again from any uploader, and an
            # override download has no MusicBrainz Release to rank another Candidate by: no
            # fallback. When nothing is unmoved (terminal failure), clean up Staging.
            leftover = None
            if not unmoved and not s.store.staging_subfolder_in_use(
                d.staging_subfolder, exclude_download_id=d.id
            ):
                _, leftover = remove_staging_dir(folder, staging_root=s.config.staging)
            return DownloadReport(
                d,
                "failed",
                percent=percent,
                speed=0.0,
                path=folder,
                notes=staging_leftover_notes(leftover),
                failures=tuple(failures),
                actions=("cancel",),
            )
        if step == "fallback":
            return await self._fall_back(s, d, folder, tuple(failures), source)
        if step == "hold_unchecked":
            return self._hold_unchecked(s, d, d.missing_flag_id or "", folder, source)
        return await self._file(s, d, folder, source)

    def _hold_unchecked(
        self, s: Services, d: Download, flag_id: str, folder: Path, source: _Source
    ) -> DownloadReport:
        """A missing-release override arrived: nothing to file it by, so the staged folder
        becomes the Flag's subject and stays in Staging. Reported once."""
        s.store.delete_download(d.id)
        reason = "Held in the Staging folder unchecked: MusicBrainz has no such Release"
        flag = s.store.flag(flag_id)
        if flag is not None:
            s.store.save_flag(
                replace(
                    flag,
                    subject=d.staging_subfolder,
                    staging_subfolder=d.staging_subfolder,
                    allow_duplicate=d.allow_duplicate,
                )
            )
        detail = (
            f"{reason}. Once it is in MusicBrainz, retry the Flag to file it (with its mbid, if "
            "the request alone doesn't find it)"
        )
        report = _flagged_report(d, folder, "missing-release", flag_id, detail)
        self._settle(s, d, report, source)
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
        self,
        s: Services,
        d: Download,
        folder: Path,
        failures: tuple[FileFailure, ...],
        source: _Source,
    ) -> DownloadReport:
        """Fall back from failed `d` to a new Candidate, once: the per-Download lock the
        caller holds already serializes overlapping checks. Offer the fallback shortlist,
        queue the top Candidate under auto_download, or mark the Release Unavailable."""
        auto = d.auto_download or s.config.auto_download
        result = await self._find_fallback(d, auto)
        self._note_awaiting_fallback(s, d, result)
        report = _fallback_report(d, folder, failures, result)
        if s.store.download(d.id) is None:  # replaced or Unavailable: reported once
            self._settle(s, d, report, source)
        return report

    def _note_awaiting_fallback(self, s: Services, d: Download, result: ItemResult) -> None:
        """A shortlist keeps `d` awaiting its choice. The tracker writes the field; if the
        record is already gone there is nothing left to mark."""
        if isinstance(result, NeedsChoice) and s.store.download(d.id) is not None:
            s.store.save_download(replace(d, awaiting_fallback=True))

    # --- manage_download -------------------------------------------------------------

    async def act(self, download_id: str, action: ManageAction) -> ManageDownloadOutcome:
        """`cancel`: cancel the transfers, delete the Staging folder and the record. `switch`:
        cancel the transfers, then fall back to a new Candidate, always offered as a
        shortlist; the folder and record go once one is queued. For a `duplicate` Download,
        `discard` deletes the staged folder and the record, and `file_anyway` files it
        beside the existing copy."""
        s = self._services()
        async with self._locked(download_id):
            return await self._act_unlocked(s, download_id, action)

    async def _act_unlocked(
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
                deleted, leftover = self.drop_download(s, d.id)
                return Discarded(d.id, deleted, leftover=leftover)
            anyway = replace(d, allow_duplicate=True, duplicate_of=())
            s.store.save_download(anyway)
            return await self._file(s, anyway, s.config.staging / d.staging_subfolder, "caller")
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
            deleted, leftover = self.drop_download(s, d.id)
            return Cancelled(d.id, deleted, leftover=leftover)
        # switch: re-read, as cancelling the transfers awaited meanwhile.
        current = s.store.download(d.id)
        if current is None:
            raise NotFound(f"no Download with ID {download_id}")
        result = await self._find_fallback(current, False)
        self._note_awaiting_fallback(s, current, result)
        assert isinstance(result, NeedsChoice | UnavailableItem)
        return result

    async def _cancel_transfers(self, s: Services, d: Download) -> None:
        latest = await s.slskd.batch_status(d.batch_id) or []
        for t in latest:
            if not t.is_completed:
                await s.slskd.cancel(d.candidate.username, t.transfer_id)

    # --- Failures, step 1: retry from the same Candidate -----------------------------

    async def _retry(
        self, s: Services, d: Download, latest: Sequence[TransferStatus]
    ) -> _Requeued | _UploaderUnreachable:
        """Re-queue the failed files of `d`'s latest batch, keeping the ones that arrived.

        The retry is used up either way. Overlapping checks retry it once: they are
        serialized by the per-Download lock, and this re-read (the same batch and retry
        count: no other check has retried or used it up yet) keeps that true even so.
        """
        followed = s.store.download(d.id)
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
        batch = await queue_files(s, d.candidate, files, d.staging_subfolder)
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

    # --- Tag and file ----------------------------------------------------------------

    async def _file(
        self, s: Services, d: Download, folder: Path, source: _Source
    ) -> DownloadReport:
        """File `d` under the process-wide filing lock, so a Flag retry cannot file at the
        same time; the caller already holds the per-Download lock."""
        async with self._filing_lock:
            return await self._file_unlocked(s, d, folder, source)

    async def file_once(self, s: Services, staged: StagedFiling) -> FilingOutcome:
        """File one staged folder (a Flag retry) under the filing lock."""
        async with self._filing_lock:
            return await self._file_staged(s, staged)

    async def _file_staged(self, s: Services, staged: StagedFiling) -> FilingOutcome:
        # Shielded: cancelling the caller mid-filing still commits the filing.
        outcome: FilingOutcome | None = None
        with anyio.CancelScope(shield=True):
            outcome = await file_staged(s, staged, save_genres=self.update_genres)
        assert outcome is not None
        return outcome

    async def _file_unlocked(
        self, s: Services, d: Download, folder: Path, source: _Source
    ) -> DownloadReport:
        current = s.store.download(d.id)
        if current is not None and current.duplicate_of:  # held by an overlapping check
            return _duplicate_report(current, folder)
        outcome = await self._file_staged(
            s,
            StagedFiling(
                folder=folder,
                release=d.release,
                track=d.track,
                wanted=d.candidate.release,
                pinned_edition=d.pinned_edition,
                allow_duplicate=d.allow_duplicate,
                genres=d.genres,
                exclude_download_id=d.id,
            ),
        )
        # Its record is deleted once filed, or once held as a weak match: the Flag follows
        # the staged folder from then on, and the Download is reported once.
        match outcome:
            case Filed(
                release=release,
                track=track,
                genres=genres,
                paths=paths,
                notes=notes,
                thin_genre=thin,
            ):
                report = _settled(
                    replace(d, release=release, track=track, genres=genres),
                    folder,
                    "filed",
                    library_paths=paths,
                    notes=notes,
                    thin_genre=thin,
                )
                self._settle(s, d, report, source)
                return report
            case HeldDuplicate(release=release, track=track, duplicates=duplicates):
                report = _hold_duplicate(
                    s, replace(d, release=release, track=track), folder, duplicates
                )
                if s.store.download(d.id) is None:  # cancelled meanwhile: reported once
                    self._settle(s, d, report, source)
                return report
            case WeakMatch(release=release, track=track, genres=genres, reason=reason):
                report = _hold_staged(
                    s,
                    replace(d, release=release, track=track, genres=genres),
                    folder,
                    "weak-match",
                    reason,
                    reason,
                )
                self._settle(s, d, report, source)
                return report
            case Failed(
                release=release,
                track=track,
                genres=genres,
                reason=reason,
                leftovers=leftovers,
            ):
                failed = replace(d, release=release, track=track, genres=genres)
                if not leftovers:
                    return self._filing_failed(s, failed, folder, reason, source)
                # Filing again would collide with the leftovers, so the Download is
                # reported once, like a weak match; its files are still in Staging.
                report = _settled(
                    failed,
                    folder,
                    "filing_failed",
                    detail=leftovers_detail(reason, leftovers),
                )
                self._settle(s, d, report, source)
                return report
        raise AssertionError(f"unexpected filing outcome: {outcome!r}")

    def _filing_failed(
        self, s: Services, d: Download, folder: Path, reason: str, source: _Source
    ) -> DownloadReport:
        """Count a failed filing. It is tried again on the next check, until FILING_ATTEMPTS
        in a row have failed: then the Download is no longer followed, and its folder is held
        in Staging under a blocking filing-failed Flag. Reported once."""
        attempts = d.filing_attempts + 1
        if s.store.download(d.id) is None:  # cancelled meanwhile: nothing to count or hold
            report = _settled(d, folder, "filing_failed", detail=reason)
            self._settle(s, d, report, source)
            return report
        if attempts < FILING_ATTEMPTS:
            s.store.save_download(replace(d, filing_attempts=attempts))
            return _settled(d, folder, "filing_failed", detail=reason)
        detail = (
            f"{reason}. Failed {attempts} times in a row, so it is no longer tried automatically: "
            "the files stay in the Staging folder. Fix the cause, then retry the Flag"
        )
        report = _hold_staged(s, d, folder, "filing-failed", reason, detail)
        self._settle(s, d, report, source)
        return report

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
            for delay in _STAGING_RECHECKS:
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


async def queue_files(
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


def leftovers_detail(reason: str, leftovers: Sequence[Path]) -> str:
    """Why a failed filing is not tried again: the undo left files that would collide."""
    stuck = ", ".join(str(p) for p in leftovers)
    return (
        f"{reason}. Not tried again: the undo left {stuck} in the Ready folder; remove them "
        "by hand, then re-request the Release"
    )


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
            allow_duplicate=d.allow_duplicate,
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
                notes=staging_leftover_notes(leftover),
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
                notes=staging_leftover_notes(result.leftover),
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


def _missing(folder: Path, names: Sequence[str]) -> list[str]:
    """Expected basenames not in `folder`. When two discs share a basename, slskd renames the
    later one (appending a number), so a name expected twice needs that many lookalikes."""
    present = (
        [p.name for p in folder.iterdir() if p.is_file()] if staging_dir_exists(folder) else []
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


def _transfer_failure(t: TransferStatus) -> FileFailure:
    reason = t.phase.value.replace("_", " ") + (f": {t.exception}" if t.exception else "")
    return FileFailure(remote_basename(t.filename), reason)
