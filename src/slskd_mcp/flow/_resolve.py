"""Step 1, Resolve, for a request by fields or free text: from what the user named to a
Release group, then to its Releases (editions) and, for a single Track, the Track itself."""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass, replace
from difflib import SequenceMatcher

from slskd_mcp.domain import (
    RecordingSummary,
    Release,
    ReleaseGroup,
    ReleaseGroupSummary,
    SearchMode,
    SearchTerms,
    Track,
)
from slskd_mcp.errors import AuthRejected, ServiceUnavailable
from slskd_mcp.flow._services import MusicBrainzPort
from slskd_mcp.flow._text import UUID, is_mbid
from slskd_mcp.search import plain

_RELEASE_URL = re.compile(rf"^https?://(?:[\w-]+\.)?musicbrainz\.org/release/({UUID})(?:[/?#].*)?$")

MAX_TIED_ARTISTS = 5
"""Artists tied at the top score whose Release groups are browsed; each costs a request."""
MAX_CLOSE = 5
"""Release groups offered when only close matches were found."""
CLOSE = 0.8
"""How alike two names must be, 0 to 1 (difflib's ratio), to be a close match: "Radiohed"
and "Radiohead" are 0.94."""

_SEARCH_NAMES = {
    SearchMode.EXACT: "an exact search",
    SearchMode.UNQUOTED: "an unquoted search",
    SearchMode.DISMAX: "a dismax search",
}
_ARTIST_BROWSE = "a look through the artist's Release groups"
_TITLE_ONLY = "a title-only search"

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
class Wanted:
    """What one request item asks for, carried across a Release group choice."""

    input: str
    terms: SearchTerms
    recording_ids: frozenset[str] = frozenset()
    """For a single Track: the recordings the search found for it."""


@dataclass(frozen=True)
class Found:
    """The Release groups that best fit, tied at the top score. Empty means missing: only
    after every looser search that applies came up empty."""

    groups: list[ReleaseGroupSummary]
    wanted: Wanted
    """With the recordings found, for a single Track."""
    tried: tuple[str, ...]
    """What ran, in order, e.g. "an exact search"."""
    close: bool = False
    """Nothing matched exactly, only closely: ask even about a single Release group."""


@dataclass(frozen=True)
class SoulseekTarget:
    """What to look for on Soulseek: the Release group, the Release to aim at, and the
    single Track, if one is wanted."""

    group: ReleaseGroup
    """Every Release a Candidate may fit: for a single Track, only those with the Track."""
    release: Release
    track: Track | None
    """The wanted Track on `release`, for a single Track."""


@dataclass(frozen=True)
class Resolved:
    """A request resolved to one Release, and for a single Track, the Track itself."""

    release: Release
    release_group: ReleaseGroup
    """What to search Soulseek for: the whole Release group for free text; only the pinned
    Release for an MBID."""
    summary: ReleaseGroupSummary | None
    """The Release group as the search listed it; None for an MBID."""
    track: Track | None
    wanted: Wanted | None
    """None for an MBID."""


@dataclass(frozen=True)
class Ambiguous:
    """More than one Release group fits, or none names the request exactly: ask."""

    groups: list[ReleaseGroupSummary]
    close: bool
    """Nothing named the request exactly, only came close."""
    wanted: Wanted


@dataclass(frozen=True)
class NotFoundResult:
    """Nothing MusicBrainz lists fits the request."""

    reason: str
    wanted: Wanted | None = None
    """None for an MBID."""
    tried: tuple[str, ...] = ()
    """What ran, in order; empty for an MBID."""
    has_group: bool = False
    """A Release group was found, but it has no Release that fits: the request is not
    missing from MusicBrainz, only unsearchable."""


async def find_release_groups(mb: MusicBrainzPort, wanted: Wanted) -> Found:
    """Search Releases, strictest first, then browse the artist's Release groups.

    MusicBrainz scores its best match 100 whatever it is, and a looser search nearly always
    returns something. What a search returns must name what was asked for (`_names`), or
    failing that come close to it (`_near`), which is asked about rather than picked. Only the
    exact fielded search is taken at its word when nothing it returns names the request."""
    terms = wanted.terms
    tried: list[str] = []
    for mode in _modes(terms):
        tried.append(_SEARCH_NAMES[mode])
        groups = await mb.search_releases(terms, mode)
        matching = [g for g in groups if _names(terms, g.artist, g.title)]
        if not matching and mode is SearchMode.EXACT and not terms.query:
            matching = groups
        if matching:
            return Found(_top(matching), wanted, tuple(tried))
        close = [g for g in groups if _near(terms.artist, terms.release, g.artist, g.title)]
        wanted_text = (terms.release or terms.query) if terms.artist is None else None
        if wanted_text:
            substring = [g for g in groups if _contains(_key(g.title), _key(wanted_text))]
            close = _unique([*close, *substring])
        if close:
            return Found(close[:MAX_CLOSE], wanted, tuple(tried), close=True)
    browsed = await _browse_artist(mb, terms, tried)
    if browsed:
        return Found(browsed, wanted, tuple(tried))
    if terms.artist and terms.release:
        fallback = await _title_only_releases(mb, terms.release, tried)
        if fallback:
            return Found(fallback[:MAX_CLOSE], wanted, tuple(tried), close=True)
    return Found([], wanted, tuple(tried))


async def find_track(mb: MusicBrainzPort, wanted: Wanted) -> Found:
    """Search recordings, strictest first; `wanted` comes back with the recordings found.
    Falls back to the named release among the artist's Release groups.

    Every recording titled as asked, credited first to the artist asked for (so "feat." and
    "with" credits count), is the song; scores don't
    tell them apart (a live take often outscores the studio one). The album is taken from
    the plain recording (no disambiguation such as "live" or "karaoke") on the most Releases,
    among its official albums credited to the artist (not a Various Artists compilation)."""
    terms = wanted.terms
    title = terms.track or ""
    tried: list[str] = []
    found = await _search_recordings(mb, terms, title, wanted, tried)
    if found is not None:
        return found
    browsed = await _browse_artist(mb, terms, tried)
    if browsed:
        return Found(browsed, wanted, tuple(tried))
    if terms.artist and terms.track:
        tried.append(_TITLE_ONLY)
        fallback = await _search_recordings(
            mb,
            SearchTerms(track=title),
            title,
            wanted,
            tried,
            record_modes=False,
            force_close=True,
        )
        if fallback is not None:
            return fallback
    return Found([], wanted, tuple(tried))


_EXCLUDED_STATUSES = frozenset({"bootleg", "promotion"})


def release_preference_key(
    release: Release, preferred_countries: Sequence[str] = ("XW",)
) -> tuple[int, int, int]:
    """Lower is more preferred: Official > Pseudo-Release > other, then `preferred_countries` in
    order, then `language == 'eng'` > `script == 'Latn'` > other."""
    status = (release.status or "").casefold()
    status_rank = 0 if status == "official" else 1 if status == "pseudo-release" else 2
    country = (release.country or "").casefold()
    folded_countries = [c.casefold() for c in preferred_countries]
    try:
        country_rank = folded_countries.index(country) if country else len(folded_countries)
    except ValueError:
        country_rank = len(folded_countries)
    language = (release.language or "").casefold()
    script = (release.script or "").casefold()
    lang_rank = 0 if language == "eng" else 1 if script == "latn" else 2
    return (status_rank, country_rank, lang_rank)


async def soulseek_target(
    mb: MusicBrainzPort,
    summary: ReleaseGroupSummary,
    wanted: Wanted,
    *,
    preferred_countries: Sequence[str] = ("XW",),
) -> SoulseekTarget | None:
    """The Release group's Releases, and the one to aim for; None when none fits."""
    releases = tuple(
        r
        for r in await mb.release_group_releases(summary.id)
        if (r.status or "").casefold() not in _EXCLUDED_STATUSES
    )
    title = wanted.terms.track
    if title:
        releases = tuple(r for r in releases if track_on(r, wanted.recording_ids, title))
    if not releases:
        return None
    # A request by fields names no edition: aim at the most preferred edition (Official,
    # preferred_countries, English/Latin) and let ranking switch to whichever edition fits.
    target = min(releases, key=lambda r: release_preference_key(r, preferred_countries))
    group = ReleaseGroup(summary.id, summary.title, summary.artist, releases)
    track = track_on(target, wanted.recording_ids, title) if title else None
    return SoulseekTarget(group, target, track)


async def resolve_free_text(
    mb: MusicBrainzPort,
    wanted: Wanted,
    *,
    still: bool = False,
    preferred_countries: Sequence[str] = ("XW",),
) -> Resolved | Ambiguous | NotFoundResult:
    """Resolve a request by fields or free text to one Release group's Release, and for a
    single Track, the Track itself. `still` words the "not found" reason for a retry."""
    find = find_track if wanted.terms.track else find_release_groups
    found = await find(mb, wanted)
    groups, wanted = found.groups, found.wanted
    if not groups:
        prefix = "MusicBrainz still has" if still else "MusicBrainz has"
        return NotFoundResult(
            f"{prefix} no official Release matching {_searched_fields(wanted.terms)}, "
            f"after {_listed(found.tried)}",
            wanted,
            found.tried,
        )
    if len(groups) > 1 or found.close:
        return Ambiguous(groups, found.close, wanted)
    summary = groups[0]
    target = await soulseek_target(mb, summary, wanted, preferred_countries=preferred_countries)
    if target is None:
        what = "with this Track " if wanted.terms.track else ""
        return NotFoundResult(
            f"MusicBrainz lists no Release {what}in {summary.artist} - {summary.title}",
            wanted,
            found.tried,
            has_group=True,
        )
    return Resolved(
        release=target.release,
        release_group=target.group,
        summary=summary,
        track=target.track,
        wanted=wanted,
    )


async def resolve_mbid(
    mb: MusicBrainzPort, text: str, track: str | None = None
) -> Resolved | NotFoundResult:
    """Resolve a MusicBrainz Release ID or URL, and on it the Track titled `track`."""
    mbid = _parse_release_id(text)
    if mbid is None:
        return NotFoundResult("not a MusicBrainz Release ID or release URL")
    release = await mb.lookup_release(mbid)
    if release is None:
        return NotFoundResult("MusicBrainz has no Release with this ID")
    matched: Track | None = None
    if track is not None:
        matches = match_track(release, track)
        if len(matches) > 1:
            titles = ", ".join(t.title for t in matches)
            return NotFoundResult(
                f"Multiple Tracks on {release.artist} - {release.title} match "
                f"{track!r}: {titles}. Retry with the exact Track title."
            )
        if not matches:
            listed = ", ".join(t.title for t in release.tracks[:20])
            extra = len(release.tracks) - 20
            suffix = f" (and {extra} more)" if extra > 0 else ""
            return NotFoundResult(
                f"No Track matching {track!r} on {release.artist} - {release.title}. "
                f"Tracks: {listed}{suffix}"
            )
        matched = matches[0]
    return Resolved(
        release=release,
        release_group=ReleaseGroup(
            release.release_group_id,
            release.release_group_title or release.title,
            release.artist,
            (release,),
        ),
        summary=None,
        track=matched,
        wanted=None,
    )


def ambiguous_question(wanted: Wanted, *, close: bool) -> str:
    """The "Did you mean" question about the Release groups that fit."""
    if close:
        return f"MusicBrainz has nothing named exactly {wanted.input}. Did you mean one of these?"
    return f"Which of these did you mean by {wanted.input}?"


def musicbrainz_error_message(e: ServiceUnavailable | AuthRejected, *, track: bool = False) -> str:
    """`e`'s message, plus where to look by hand when MusicBrainz answered 503."""
    message = str(e)
    if isinstance(e, ServiceUnavailable) and e.service == "musicbrainz" and e.status_code == 503:
        hint = MUSICBRAINZ_503_TRACK_HINT if track else MUSICBRAINZ_503_HINT
        return f"{message}. {hint}"
    return message


def _parse_release_id(text: str) -> str | None:
    text = text.strip()
    if is_mbid(text):
        return text.lower()
    if match := _RELEASE_URL.match(text):
        return match.group(1).lower()
    return None


def _listed(things: Sequence[str]) -> str:
    """ "a", "a and b", "a, b and c"."""
    return " and ".join(filter(None, [", ".join(things[:-1]), things[-1]]))


def _searched_fields(terms: SearchTerms) -> str:
    """Format the non-empty search fields for a "not found" reason."""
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


def track_on(release: Release, recording_ids: Collection[str], title: str) -> Track | None:
    """The Track on `release` that is one of `recording_ids`, else the first with `title`."""
    by_recording = (t for t in release.tracks if t.recording_id and t.recording_id in recording_ids)
    by_title = (t for t in release.tracks if _same_title(t.title, title))
    return next(by_recording, None) or next(by_title, None)


def _found_recordings(
    recordings: Sequence[RecordingSummary],
    wanted: Wanted,
    tried: list[str],
    *,
    close: bool = False,
    limit: int | None = None,
) -> Found:
    groups = _unique(g for r in recordings for g in r.release_groups)
    if groups and not close and wanted.terms.artist is not None:
        groups = list(_preferred_groups(tuple(groups)))
    ids = frozenset(r.id for r in recordings)
    cap = MAX_CLOSE if close else (limit if limit is not None else len(groups))
    return Found(groups[:cap], Wanted(wanted.input, wanted.terms, ids), tuple(tried), close)


_PRIMARY_TYPE_RANK = {"album": 0, "ep": 1, "single": 2}


def _group_rank(group: ReleaseGroupSummary) -> tuple[int, bool]:
    """Prefer Album > EP > Single, and within each tier prefer no secondary types."""
    return (
        _PRIMARY_TYPE_RANK.get((group.primary_type or "").casefold(), 3),
        bool(group.secondary_types),
    )


def _preferred_groups(groups: tuple[ReleaseGroupSummary, ...]) -> tuple[ReleaseGroupSummary, ...]:
    best = min(_group_rank(g) for g in groups)
    return tuple(g for g in groups if _group_rank(g) == best)


def _on_the_artists_albums(
    recordings: Iterable[RecordingSummary],
    artist: str | None,
    alike: Callable[[str | None, str], bool],
) -> list[RecordingSummary]:
    """The recordings with only their Release groups credited to `artist`; those left with
    none are dropped."""
    kept: list[RecordingSummary] = []
    for r in recordings:
        groups = tuple(g for g in r.release_groups if alike(artist, g.artist))
        if groups:
            kept.append(replace(r, release_groups=_preferred_groups(groups)))
    return kept


def _most_released(recordings: Sequence[RecordingSummary]) -> list[RecordingSummary]:
    """The plain recordings, if there are any, on the most Releases."""
    plain_ones = [r for r in recordings if not r.disambiguation] or list(recordings)
    if not plain_ones:
        return []
    most = max(r.release_count for r in plain_ones)
    return [r for r in plain_ones if r.release_count == most]


def _most_released_per_artist(recordings: Sequence[RecordingSummary]) -> list[RecordingSummary]:
    """Each artist's most-released recording, ordered by highest release_count descending."""
    by_artist: dict[str, list[RecordingSummary]] = {}
    for r in recordings:
        by_artist.setdefault(_key(r.artist), []).append(r)
    picked: list[RecordingSummary] = []
    for artist_recs in by_artist.values():
        picked.extend(_most_released(artist_recs))
    picked.sort(key=lambda r: r.release_count, reverse=True)
    return picked


async def _title_only_releases(
    mb: MusicBrainzPort, release: str, tried: list[str]
) -> list[ReleaseGroupSummary]:
    """Fallback search without `artist`, matching exact, close, or substring-prefixed titles."""
    tried.append(_TITLE_ONLY)
    title_only = SearchTerms(release=release)
    for mode in _modes(title_only):
        groups = await mb.search_releases(title_only, mode)
        matching = [g for g in groups if _title_matches(g.title, release)]
        if matching:
            return _unique(matching)
    return []


async def _search_recordings(
    mb: MusicBrainzPort,
    terms: SearchTerms,
    title: str,
    wanted: Wanted,
    tried: list[str],
    *,
    record_modes: bool = True,
    force_close: bool = False,
) -> Found | None:
    """Search recordings across modes, returning the first exact or close match."""
    for mode in _modes(terms):
        if record_modes:
            tried.append(_SEARCH_NAMES[mode])
        recordings = await mb.search_recordings(terms, mode)
        the_song = [
            r for r in recordings if _same_title(r.title, title) and _leads(terms.artist, r.artist)
        ]
        on_releases = _on_the_artists_albums(the_song, terms.artist, _same_artist)
        chosen = (
            _most_released(on_releases)
            if terms.artist is not None
            else _most_released_per_artist(on_releases)
        )
        if chosen:
            limit = MAX_CLOSE if terms.artist is None else None
            return _found_recordings(chosen, wanted, tried, close=force_close, limit=limit)
        close = _on_the_artists_albums(
            [r for r in recordings if _near(terms.artist, title, r.artist, r.title)],
            terms.artist,
            _near_artist,
        )
        if close:
            return _found_recordings(close, wanted, tried, close=True)
    return None


def _title_matches(title: str, wanted: str) -> bool:
    return (
        _same_title(title, wanted) or _alike(title, wanted) or _contains(_key(title), _key(wanted))
    )


def _names(terms: SearchTerms, artist: str, title: str) -> bool:
    """Whether a Release group by `artist` titled `title` is the one the terms name: each
    named field the same, ignoring case and punctuation; for free text, the title and the
    artist both in it (or the text just the title)."""
    if terms.release and not _same_title(title, terms.release):
        return False
    if not _same_artist(terms.artist, artist):
        return False
    if terms.query:
        text = _key(terms.query)
        return _contains(text, _key(title)) and (
            bool(terms.artist) or _contains(text, _key(artist)) or text == _key(title)
        )
    return True


def _near(wanted_artist: str | None, wanted_title: str | None, artist: str, title: str) -> bool:
    """Whether a fielded request comes close to `artist` and `title`, as a misspelling would.
    Free text has no fields to compare, so nothing comes close to it."""
    if not wanted_title:
        return False
    return _alike(wanted_title, title) and _near_artist(wanted_artist, artist)


def _near_artist(wanted: str | None, artist: str) -> bool:
    return wanted is None or _alike(wanted, artist)


def _same_artist(wanted: str | None, artist: str) -> bool:
    return wanted is None or _key(wanted) == _key(artist)


def _leads(wanted: str | None, credit: str) -> bool:
    """Whether `wanted` is the credit, or the first name in it ("X feat. Y", "X with Y")."""
    if wanted is None:
        return True
    return f"{_key(credit)} ".startswith(f"{_key(wanted)} ")


def _alike(a: str, b: str) -> bool:
    return SequenceMatcher(None, _key(a), _key(b)).ratio() >= CLOSE


def _contains(text: str, words: str) -> bool:
    return bool(words) and f" {words} " in f" {text} "


def _key(text: str) -> str:
    """`text` as compared: casefolded, "&" read as "and", punctuation removed."""
    return plain(text.casefold().replace("&", " and "))


def _modes(terms: SearchTerms) -> list[SearchMode]:
    fielded = terms.artist or terms.release or terms.track
    # Without fields, the unquoted search would send the same query again.
    return [m for m in SearchMode if fielded or m is not SearchMode.UNQUOTED]


async def _browse_artist(
    mb: MusicBrainzPort, terms: SearchTerms, tried: list[str]
) -> list[ReleaseGroupSummary]:
    """The named release among the named artist's own Release groups. Artists tied at the top
    score are each browsed, as Release groups tied at the top are each offered."""
    if not (terms.artist and terms.release):
        return []
    tried.append(_ARTIST_BROWSE)
    artists = await mb.search_artists(terms.artist)
    if not artists:
        return []
    best = artists[0].score
    tied = [a for a in artists if a.score == best][:MAX_TIED_ARTISTS]
    found: list[ReleaseGroupSummary] = []
    for artist in tied:
        groups = await mb.artist_release_groups(artist.id)
        found += [g for g in groups if _same_title(g.title, terms.release)]
    return _unique(found)


def _top(groups: Sequence[ReleaseGroupSummary]) -> list[ReleaseGroupSummary]:
    best = max(g.score for g in groups)
    return [g for g in groups if g.score == best]


def _unique(groups: Iterable[ReleaseGroupSummary]) -> list[ReleaseGroupSummary]:
    seen: dict[str, ReleaseGroupSummary] = {}
    for g in groups:
        seen.setdefault(g.id, g)
    return list(seen.values())


def _same_title(a: str, b: str) -> bool:
    return _key(a) == _key(b)


def match_track(release: Release, title: str) -> tuple[Track, ...]:
    """Tracks on `release` matching `title`: exact normalized match first, else substring."""
    exact = tuple(t for t in release.tracks if _same_title(t.title, title))
    if exact:
        return (exact[0],)
    needle = _key(title)
    if not needle:
        return ()
    return tuple(t for t in release.tracks if needle in _key(t.title))
