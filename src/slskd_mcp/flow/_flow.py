"""The request → choose → download workflow, step by step."""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from slskd_mcp.domain import (
    Candidate,
    Download,
    RankingPrefs,
    Release,
    ReleaseGroup,
    TransferStatus,
)
from slskd_mcp.errors import AuthRejected, NotFound, ServiceUnavailable
from slskd_mcp.flow._results import (
    CandidateChoice,
    ChoiceExpired,
    ChooseResult,
    DownloadReport,
    FileFailure,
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
from slskd_mcp.ranking import rank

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
        group = await self._release_group(s, release)

        # 4. Search and 5. Rank
        prefs = RankingPrefs(
            quality=s.config.download.quality,
            duration_tolerance_s=s.config.download.duration_tolerance,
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
            return await self._queue(s, _auto_pick(candidates))
        shortlist = candidates[: s.config.download.shortlist_size]
        return NeedsChoice(release, _question(release), self._offer(s, shortlist))

    async def _release_group(self, s: Services, release: Release) -> ReleaseGroup:
        editions = await s.musicbrainz.release_group_releases(release.release_group_id)
        others = tuple(r for r in editions if r.id != release.id)
        return ReleaseGroup(
            release.release_group_id, release.title, release.artist, (release, *others)
        )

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

    async def choose(self, choice_id: str) -> ChooseResult:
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
        )
        self._downloads[download.id] = download
        return Queued(download)

    def _staging_subfolder(self, s: Services, release: Release) -> str:
        year = f" ({release.year})" if release.year else ""
        base = _safe_folder_name(f"{release.artist} - {release.title}{year}")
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
            reports = [await self._report(s, d) for d in downloads]
            settled = any(r.state != "in_progress" for r in reports)
            remaining = deadline - s.clock.monotonic()
            if settled or remaining <= 0 or not downloads:
                return reports
            await s.clock.sleep(min(POLL_INTERVAL, remaining))

    async def _report(self, s: Services, d: Download) -> DownloadReport:
        folder = s.config.staging / d.staging_subfolder
        transfers = await s.slskd.batch_status(d.batch_id)
        if transfers is None:
            failure = FileFailure("*", "slskd no longer knows this batch")
            return DownloadReport(d, "failed", 0.0, 0.0, folder, (failure,))

        total = sum(t.size for t in transfers) or 1
        done = sum(t.bytes_transferred for t in transfers)
        percent = round(100 * done / total, 1)
        speed = sum(t.average_speed for t in transfers if t.is_in_progress)
        if not all(t.is_completed for t in transfers):
            return DownloadReport(d, "in_progress", percent, speed, folder)

        failures = [
            FileFailure(_basename(f.filename), f"not queued: {f.message}")
            for f in d.enqueue_failures
        ]
        failures += [_transfer_failure(t) for t in transfers if not t.is_succeeded]
        if not failures:
            failures = await self._missing_from_staging(s, folder, transfers)
        state = "failed" if failures else "succeeded"
        return DownloadReport(d, state, percent, 0.0, folder, tuple(failures))

    async def _missing_from_staging(
        self, s: Services, folder: Path, transfers: Sequence[TransferStatus]
    ) -> list[FileFailure]:
        names = [_basename(t.filename) for t in transfers]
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


def _auto_pick(candidates: Sequence[Candidate]) -> Candidate:
    """Without a person to see an edition switch, prefer the Release that was asked for."""
    return next((c for c in candidates if not c.edition_switched), candidates[0])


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
    year = f" ({release.year})" if release.year else ""
    return (
        f"Which Soulseek folder should be downloaded for {release.artist} - {release.title}{year}?"
    )


def _safe_folder_name(name: str) -> str:
    return _UNSAFE_PATH_CHARS.sub("_", name).strip(" .") or "Release"


def _basename(remote_path: str) -> str:
    return remote_path.rpartition("\\")[2]


def _transfer_failure(t: TransferStatus) -> FileFailure:
    reason = t.phase.value.replace("_", " ") + (f": {t.exception}" if t.exception else "")
    return FileFailure(_basename(t.filename), reason)
