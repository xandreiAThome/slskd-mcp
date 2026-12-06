"""MusicBrainz web service client: one serialized queue at 1.1 s spacing, backoff on a 503
or a failed connection."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import cast

import httpx
from pydantic import BaseModel, ConfigDict, Field

from slskd_mcp.clients.http import Throttle, async_client, backoff_delays, user_agent
from slskd_mcp.domain import (
    ArtistCredit,
    ArtistSummary,
    Clock,
    CreditedArtist,
    Genre,
    RecordingSummary,
    Release,
    ReleaseGroupSummary,
    SearchMode,
    SearchTerms,
    Track,
    UrlLinks,
)
from slskd_mcp.errors import ServiceUnavailable

BASE_URL = "https://musicbrainz.org/ws/2"
MIN_INTERVAL = 1.1
"""Seconds between requests: live, exactly 1.0 s drew a 503 on over a third of them."""
RETRY_DELAYS = backoff_delays(2.0, 4)  # 2, 4, 8, 16 s
PAGE_SIZE = 100

_LOOKUP_INC = (
    "artist-credits recordings media release-groups genres labels "
    "isrcs artist-rels recording-level-rels work-rels work-level-rels"
)
_BROWSE_INC = "artist-credits labels media recordings release-groups genres"
SEARCH_LIMIT = 50
DISMAX_PAGES = 4
"""dismax can't filter, so its search pages on while a page holds no official album; this
many pages at most."""
_BROWSED_SCORE = 100
"""A browsed Release group has no search score; it was named exactly, so it counts as a full
match."""
_ELIGIBLE_RELEASE = 'status:(official OR "pseudo-release") AND primarytype:(album OR ep OR single)'
_ALLOWED_STATUSES = frozenset({"official", "pseudo-release"})
_ALLOWED_PRIMARY_TYPES = frozenset({"album", "ep", "single"})
_LUCENE_SPECIAL = re.compile(r'([+\-&|!(){}\[\]^"~*?:\\/])')
_LUCENE_OPERATOR = re.compile(r"\b(AND|OR|NOT)\b")
_NO_LABEL = "[no label]"
"""MusicBrainz's special label for a self-release: not a label name for the tags."""


class MusicBrainz:
    """One instance per process: its queue is what keeps us at 1 req/s."""

    def __init__(self, http: httpx.AsyncClient, clock: Clock) -> None:
        self._http = http
        self._throttle = Throttle(clock, MIN_INTERVAL)

    @classmethod
    def create(
        cls,
        *,
        contact: str,
        clock: Clock,
        transport: httpx.AsyncBaseTransport | None = None,
        base_url: str = BASE_URL,
    ) -> MusicBrainz:
        http = async_client(
            base_url,
            headers={"User-Agent": user_agent(contact), "Accept": "application/json"},
            transport=transport,
        )
        return cls(http, clock)

    async def aclose(self) -> None:
        await self._http.aclose()

    async def lookup_release(
        self,
        mbid: str,
        *,
        retries: bool = True,
        request_timeout: float | None = None,
    ) -> Release | None:
        """The Release with its tracklist, or None when the MBID is unknown or malformed."""
        response = await self._get(
            f"/release/{mbid}",
            {"inc": _LOOKUP_INC},
            retries=retries,
            request_timeout=request_timeout,
        )
        if response.status_code in (400, 404):
            return None
        _raise_for_status(response)
        return _WireRelease.model_validate(response.json()).to_domain(None)

    async def release_group_releases(self, release_group_id: str) -> tuple[Release, ...]:
        """Every Release (edition) in a Release group, with tracklists."""
        releases: list[Release] = []
        offset = 0
        while True:
            response = await self._get(
                "/release",
                {
                    "release-group": release_group_id,
                    "inc": _BROWSE_INC,
                    "limit": str(PAGE_SIZE),
                    "offset": str(offset),
                },
            )
            if response.status_code == 404:
                return ()
            _raise_for_status(response)
            page = _WireBrowse.model_validate(response.json())
            releases.extend(r.to_domain(release_group_id) for r in page.releases)
            offset += len(page.releases)
            # A page with recordings can hold fewer than `limit` Releases; page by what came back.
            if not page.releases or offset >= page.release_count:
                return tuple(releases)

    async def search_releases(
        self, terms: SearchTerms, mode: SearchMode
    ) -> list[ReleaseGroupSummary]:
        """The official album Release groups whose Releases match, best score first.

        A Release group with several matching Releases counts once, at its best score."""
        fields = [("release", terms.release), ("artist", terms.artist)]

        def found(page: _WireReleaseSearch) -> list[ReleaseGroupSummary]:
            return _by_score(
                _group_summary(r.release_group, _credit_name(r.artist_credit), r.score)
                for r in page.releases
                if r.release_group and _is_eligible_release(r.status, r.release_group)
            )

        params = _search_params(fields, terms.query, mode)
        return await self._search("/release", params, mode, _WireReleaseSearch, found)

    async def search_recordings(
        self, terms: SearchTerms, mode: SearchMode
    ) -> list[RecordingSummary]:
        """Matching recordings that are on an official album, best score first, each with
        those albums' Release groups."""
        fields = [
            ("recording", terms.track),
            ("artist", terms.artist),
            ("release", terms.release),
        ]

        def found(page: _WireRecordingSearch) -> list[RecordingSummary]:
            recordings: list[RecordingSummary] = []
            for rec in page.recordings:
                artist = _credit_name(rec.artist_credit)
                groups = _by_score(
                    _group_summary(
                        r.release_group, _credit_name(r.artist_credit) or artist, rec.score
                    )
                    for r in rec.releases
                    if r.release_group and _is_eligible_release(r.status, r.release_group)
                )
                if groups:
                    recordings.append(
                        RecordingSummary(
                            rec.id,
                            rec.title,
                            artist,
                            rec.score,
                            tuple(groups),
                            disambiguation=rec.disambiguation or None,
                            release_count=len(rec.releases),
                        )
                    )
            return sorted(recordings, key=lambda r: -r.score)

        params = _search_params(fields, terms.query, mode)
        return await self._search("/recording", params, mode, _WireRecordingSearch, found)

    async def search_artists(self, name: str) -> list[ArtistSummary]:
        """Artists named like `name`, best score first."""
        response = await self._get(
            "/artist", {"query": f'artist:"{_escape(name)}"', "limit": str(SEARCH_LIMIT)}
        )
        _raise_for_status(response)
        page = _WireArtistSearch.model_validate(response.json())
        artists = [ArtistSummary(a.id, a.name, a.score) for a in page.artists]
        return sorted(artists, key=lambda a: -a.score)

    async def artist_release_groups(self, artist_id: str) -> list[ReleaseGroupSummary]:
        """The artist's Album, EP and Single Release groups, in MusicBrainz's order."""
        groups: list[ReleaseGroupSummary] = []
        offset = 0
        while True:
            response = await self._get(
                "/release-group",
                {
                    "artist": artist_id,
                    "type": "album|ep|single",
                    "inc": "artist-credits",
                    "limit": str(PAGE_SIZE),
                    "offset": str(offset),
                },
            )
            if response.status_code == 404:
                return []
            _raise_for_status(response)
            page = _WireReleaseGroupBrowse.model_validate(response.json())
            groups += [
                _group_summary(g, _credit_name(g.artist_credit), _BROWSED_SCORE)
                for g in page.release_groups
                if _is_allowed_primary_type(g)
            ]
            offset += len(page.release_groups)
            if not page.release_groups or offset >= page.release_group_count:
                return groups

    async def artist_genres(self, artist_id: str) -> tuple[Genre, ...]:
        """The artist's MusicBrainz genres, as listed (unsorted); none for an unknown artist."""
        response = await self._get(f"/artist/{artist_id}", {"inc": "genres"})
        if response.status_code in (400, 404):
            return ()
        _raise_for_status(response)
        return _WireArtistGenres.model_validate(response.json()).to_domain()

    async def url_lookup(self, url: str) -> UrlLinks:
        """The Releases and Release groups MusicBrainz links to `url` (a Discogs release or
        master); none when no MusicBrainz entity has it."""
        response = await self._get(
            "/url", {"resource": url, "inc": "release-rels release-group-rels"}
        )
        if response.status_code in (400, 404):
            return UrlLinks()
        _raise_for_status(response)
        return _WireUrl.model_validate(response.json()).to_domain()

    async def _search[P: _WireSearchPage, T](
        self,
        path: str,
        params: dict[str, str],
        mode: SearchMode,
        page_type: type[P],
        found: Callable[[P], list[T]],
    ) -> list[T]:
        """What `found` keeps of a search's first page.

        Every term is escaped, so no 400 is expected; should one come, this search finds
        nothing and the looser ones still run. dismax applies no filter, so a page can be all
        non-albums: it pages on while a page keeps nothing, up to DISMAX_PAGES.
        """
        pages = DISMAX_PAGES if mode is SearchMode.DISMAX else 1
        offset = 0
        for _ in range(pages):
            response = await self._get(
                path, {**params, "offset": str(offset)} if offset else params
            )
            if response.status_code == 400:
                return []
            _raise_for_status(response)
            page = page_type.model_validate(response.json())
            kept = found(page)
            offset += page.size
            if kept or not page.size or offset >= page.count:
                return kept
        return []

    async def _get(
        self,
        path: str,
        params: dict[str, str],
        *,
        retries: bool = True,
        request_timeout: float | None = None,
    ) -> httpx.Response:
        """The response, after backing off and retrying a 503 or a failed connection."""
        params = {**params, "fmt": "json"}
        delays = RETRY_DELAYS if retries else ()
        async with self._throttle.lock:
            await self._throttle.wait_turn()
            reply = await self._send(path, params, request_timeout=request_timeout)
            for delay in delays:
                if isinstance(reply, httpx.Response) and reply.status_code != 503:
                    return reply
                await self._throttle.wait_turn(extra_delay=max(delay, _retry_after(reply)))
                reply = await self._send(path, params, request_timeout=request_timeout)
        if isinstance(reply, httpx.TransportError):
            raise ServiceUnavailable(
                "musicbrainz", f"request failed: {type(reply).__name__}"
            ) from reply
        if reply.status_code == 503:
            raise ServiceUnavailable(
                "musicbrainz", "busy: still answering 503 after backing off", status_code=503
            )
        return reply

    async def _send(
        self, path: str, params: dict[str, str], *, request_timeout: float | None = None
    ) -> httpx.Response | httpx.TransportError:
        """The response, or the transport error to retry like a 503."""
        try:
            if request_timeout is None:
                return await self._http.get(path, params=params)
            return await self._http.get(path, params=params, timeout=request_timeout)
        except httpx.TransportError as e:
            return e
        except httpx.HTTPError as e:
            raise ServiceUnavailable("musicbrainz", f"request failed: {type(e).__name__}") from e


def _retry_after(reply: httpx.Response | httpx.TransportError) -> float:
    """The seconds a 503's Retry-After asks for; 0 when it gives none in seconds."""
    if not isinstance(reply, httpx.Response):
        return 0.0
    try:
        return max(float(reply.headers.get("Retry-After", "")), 0.0)
    except ValueError:
        return 0.0


def _raise_for_status(response: httpx.Response) -> None:
    if response.is_error:
        raise ServiceUnavailable("musicbrainz", f"HTTP {response.status_code}")


# --- Search queries -------------------------------------------------------------------


def _escape(text: str) -> str:
    return _LUCENE_SPECIAL.sub(r"\\\1", text)


def _words(text: str) -> str:
    """`text` escaped for an unquoted field, with AND, OR and NOT quoted so they are read as
    words of a title rather than operators."""
    return _LUCENE_OPERATOR.sub(r'"\1"', _escape(text))


def _search_params(
    fields: list[tuple[str, str | None]], query: str | None, mode: SearchMode
) -> dict[str, str]:
    """Search parameters for the named fields plus any free-text `query`.

    A free-text `query` is escaped like an unquoted field: MusicBrainz answers stray Lucene
    syntax with a 200 of unrelated matches, never a 400, so none of it may reach the parser.
    """
    present = [(name, value) for name, value in fields if value]
    params = {"limit": str(SEARCH_LIMIT)}
    if mode is SearchMode.DISMAX:
        # dismax reads plain text: no fields, no filter; the filter is applied afterwards.
        ordered = sorted(present, key=lambda f: f[0] != "artist")
        words = [value for _, value in ordered] + ([query] if query else [])
        return {**params, "query": " ".join(words), "dismax": "true"}
    if mode is SearchMode.EXACT:
        clauses = [f'{name}:"{_escape(value)}"' for name, value in present]
    else:
        clauses = [f"{name}:({_words(value)})" for name, value in present]
    if query:
        clauses.insert(0, f"({_words(query)})")
    return {**params, "query": " AND ".join([*clauses, _ELIGIBLE_RELEASE])}


def _is_allowed_primary_type(group: _WireReleaseGroup) -> bool:
    return (group.primary_type or "").casefold() in _ALLOWED_PRIMARY_TYPES


def _is_eligible_release(status: str | None, group: _WireReleaseGroup) -> bool:
    return (status or "").casefold() in _ALLOWED_STATUSES and _is_allowed_primary_type(group)


def _group_summary(group: _WireReleaseGroup, artist: str, score: int) -> ReleaseGroupSummary:
    """A search's Release group has no first-release-date: only a browse gives one."""
    return ReleaseGroupSummary(
        id=group.id,
        title=group.title or "",
        artist=artist,
        first_release_date=group.first_release_date or None,
        score=score,
        disambiguation=group.disambiguation or None,
        primary_type=group.primary_type or None,
        secondary_types=tuple(group.secondary_types),
    )


def _by_score(summaries: Iterable[ReleaseGroupSummary]) -> list[ReleaseGroupSummary]:
    """One entry per Release group, at its best score; best score first."""
    best: dict[str, ReleaseGroupSummary] = {}
    for s in summaries:
        seen = best.get(s.id)
        if seen is None or s.score > seen.score:
            best[s.id] = s
    return sorted(best.values(), key=lambda s: -s.score)


def _credit_name(credits: list[_WireCredit]) -> str:
    credit = _credit(credits)
    return credit.name if credit else ""


# --- Wire models: raw JSON stays inside this module ----------------------------


class _Wire(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)


class _WireArtist(_Wire):
    id: str
    sort_name: str = Field(alias="sort-name")


class _WireCredit(_Wire):
    name: str
    joinphrase: str = ""
    artist: _WireArtist


def _credit(credits: list[_WireCredit]) -> ArtistCredit | None:
    if not credits:
        return None
    return ArtistCredit(
        tuple(
            CreditedArtist(c.artist.id, c.name, c.artist.sort_name, c.joinphrase) for c in credits
        )
    )


class _Credited(_Wire):
    artist_credit: list[_WireCredit] = Field(
        default_factory=lambda: cast(list[_WireCredit], []), alias="artist-credit"
    )


class _WireRelationArtist(_Wire):
    id: str = ""
    name: str = ""
    sort_name: str = Field(default="", alias="sort-name")


class _WireWorkRelation(_Wire):
    type: str = ""
    artist: _WireRelationArtist | None = None


class _WireWork(_Wire):
    id: str = ""
    title: str = ""
    disambiguation: str | None = None
    language: str | None = None
    languages: list[str] = Field(default_factory=lambda: cast(list[str], []))
    relations: list[_WireWorkRelation] = Field(
        default_factory=lambda: cast(list[_WireWorkRelation], [])
    )


class _WireRelation(_Wire):
    type: str = ""
    artist: _WireRelationArtist | None = None
    work: _WireWork | None = None
    attributes: list[str] = Field(default_factory=lambda: cast(list[str], []))
    attribute_credits: dict[str, str] = Field(
        default_factory=lambda: cast(dict[str, str], {}), alias="attribute-credits"
    )


class _WireGenre(_Wire):
    name: str
    count: int = 0


def _genres(genres: list[_WireGenre]) -> tuple[Genre, ...]:
    return tuple(Genre(g.name, g.count) for g in genres)


class _WithGenres(_Wire):
    genres: list[_WireGenre] = Field(default_factory=lambda: cast(list[_WireGenre], []))


class _WireTrackRecording(_WithGenres):
    id: str = ""
    isrcs: list[str] = Field(default_factory=lambda: cast(list[str], []))
    relations: list[_WireRelation] = Field(default_factory=lambda: cast(list[_WireRelation], []))


class _WireTrack(_Credited):
    id: str | None = None
    number: str | None = None
    position: int
    title: str
    length: int | None = None
    recording: _WireTrackRecording = Field(default_factory=_WireTrackRecording)


class _WireMedium(_Wire):
    position: int
    format: str | None = None
    title: str | None = None
    tracks: list[_WireTrack] = Field(default_factory=lambda: cast(list[_WireTrack], []))


class _WireArtistGenres(_WithGenres):
    def to_domain(self) -> tuple[Genre, ...]:
        return _genres(self.genres)


class _WireLinked(_Wire):
    id: str


class _WireUrlRelation(_Wire):
    release: _WireLinked | None = None
    release_group: _WireLinked | None = Field(default=None, alias="release_group")


class _WireUrl(_Wire):
    relations: list[_WireUrlRelation] = Field(
        default_factory=lambda: cast(list[_WireUrlRelation], [])
    )

    def to_domain(self) -> UrlLinks:
        return UrlLinks(
            release_ids=tuple(dict.fromkeys(r.release.id for r in self.relations if r.release)),
            release_group_ids=tuple(
                dict.fromkeys(r.release_group.id for r in self.relations if r.release_group)
            ),
        )


class _WireReleaseGroup(_WithGenres):
    id: str
    title: str | None = None
    first_release_date: str | None = Field(default=None, alias="first-release-date")
    disambiguation: str | None = None
    primary_type: str | None = Field(default=None, alias="primary-type")
    secondary_types: list[str] = Field(
        default_factory=lambda: cast(list[str], []), alias="secondary-types"
    )


class _WireLabel(_Wire):
    name: str | None = None


class _WireLabelInfo(_Wire):
    catalog_number: str | None = Field(default=None, alias="catalog-number")
    label: _WireLabel | None = None


class _WireTextRepresentation(_Wire):
    script: str | None = None
    language: str | None = None


class _WireRelease(_Credited, _WithGenres):
    id: str
    title: str
    date: str | None = None
    country: str | None = None
    status: str | None = None
    barcode: str | None = None
    asin: str | None = None
    disambiguation: str | None = None
    release_group: _WireReleaseGroup | None = Field(default=None, alias="release-group")
    media: list[_WireMedium] = Field(default_factory=lambda: cast(list[_WireMedium], []))
    label_info: list[_WireLabelInfo] = Field(
        default_factory=lambda: cast(list[_WireLabelInfo], []), alias="label-info"
    )
    text_representation: _WireTextRepresentation = Field(
        default_factory=_WireTextRepresentation, alias="text-representation"
    )
    relations: list[_WireRelation] = Field(default_factory=lambda: cast(list[_WireRelation], []))

    def to_domain(self, release_group_id: str | None) -> Release:
        group = self.release_group
        group_id = release_group_id or (group.id if group else "")
        release_roles = _extract_role_credits(self.relations)
        tracks: list[Track] = []
        work_languages: list[str] = []
        for medium in sorted(self.media, key=lambda m: m.position):
            disctitle = medium.title or None
            for track in sorted(medium.tracks, key=lambda t: t.position):
                parsed, langs = _track_to_domain(medium, track, disctitle, release_roles)
                tracks.append(parsed)
                work_languages.extend(langs)
        # Like beets' own MusicBrainz plugin: the first label and its catalogue number.
        first_label = self.label_info[0] if self.label_info else None
        label = first_label.label.name if first_label and first_label.label else None
        catalog_numbers = tuple(
            dict.fromkeys(li.catalog_number for li in self.label_info if li.catalog_number)
        )
        language = self.text_representation.language or None
        raw_languages: list[str] = [language] if language is not None else []
        raw_languages.extend(lang for lang in work_languages if lang)
        languages = tuple(dict.fromkeys(raw_languages))
        credit = _credit(self.artist_credit)
        return Release(
            id=self.id,
            title=self.title,
            artist=credit.name if credit else "",
            date=self.date or None,
            country=self.country,
            release_group_id=group_id,
            medium_count=len(self.media),
            tracks=tuple(tracks),
            original_date=(group.first_release_date or None) if group else None,
            credit=credit,
            label=label if label != _NO_LABEL else None,
            catalog_number=(first_label.catalog_number or None) if first_label else None,
            catalog_numbers=catalog_numbers,
            primary_type=group.primary_type if group else None,
            secondary_types=tuple(group.secondary_types) if group else (),
            status=self.status or None,
            barcode=self.barcode or None,
            asin=self.asin or None,
            disambiguation=self.disambiguation or None,
            release_group_title=(group.title or None) if group else None,
            release_group_disambiguation=(group.disambiguation or None) if group else None,
            script=self.text_representation.script or None,
            language=language,
            languages=languages,
            genres=_genres(self.genres),
            release_group_genres=_genres(group.genres) if group else (),
        )


_ARRANGER_REL_TYPES = frozenset({"arranger", "instrument arranger", "vocal arranger"})
_ENGINEER_REL_TYPES = frozenset({"engineer", "recording", "mastering", "audio", "sound"})
_DIRECTOR_REL_TYPES = frozenset({"director", "art direction"})
_PERFORMER_REL_TYPES = frozenset({"performer", "instrument", "vocal"})
_PERFORMER_QUALIFIERS = frozenset({"additional", "guest", "solo", "minor"})


def _str_list() -> list[str]:
    return []


def _performer_list() -> list[tuple[str, str]]:
    return []


def _performer_roles(rel: _WireRelation) -> list[str]:
    qualifiers = [a for a in rel.attributes if a in _PERFORMER_QUALIFIERS]
    roles = [
        rel.attribute_credits.get(a, a) for a in rel.attributes if a not in _PERFORMER_QUALIFIERS
    ]
    prefix = " ".join(qualifiers)
    if roles:
        return [f"{prefix} {r}" if prefix else r for r in roles]
    if rel.type == "vocal":
        return [f"{prefix} vocals" if prefix else "vocals"]
    return [prefix]


@dataclass
class _RoleCredits:
    arrangers: list[str] = field(default_factory=_str_list)
    producers: list[str] = field(default_factory=_str_list)
    conductors: list[str] = field(default_factory=_str_list)
    engineers: list[str] = field(default_factory=_str_list)
    mixers: list[str] = field(default_factory=_str_list)
    directors: list[str] = field(default_factory=_str_list)
    performers: list[tuple[str, str]] = field(default_factory=_performer_list)


def _extract_role_credits(relations: Iterable[_WireRelation]) -> _RoleCredits:
    roles = _RoleCredits()
    for rel in relations:
        if rel.artist is None or not rel.artist.name:
            continue
        name = rel.artist.name
        if rel.type in _ARRANGER_REL_TYPES:
            roles.arrangers.append(name)
        elif rel.type == "producer":
            roles.producers.append(name)
        elif rel.type == "conductor":
            roles.conductors.append(name)
        elif rel.type in _ENGINEER_REL_TYPES:
            roles.engineers.append(name)
        elif rel.type == "mix":
            roles.mixers.append(name)
        elif rel.type in _DIRECTOR_REL_TYPES:
            roles.directors.append(name)
        elif rel.type in _PERFORMER_REL_TYPES:
            for role in _performer_roles(rel):
                roles.performers.append((role, name))
    return roles


def _track_to_domain(
    medium: _WireMedium,
    track: _WireTrack,
    disctitle: str | None,
    release_roles: _RoleCredits,
) -> tuple[Track, list[str]]:
    rec = track.recording
    roles = _extract_role_credits(rec.relations)
    remixers: list[str] = []
    composers: list[str] = []
    composer_sorts: list[str] = []
    lyricists: list[str] = []
    works: list[_WireWork] = []
    work_languages: list[str] = []
    for rel in rec.relations:
        if rel.artist is not None and rel.artist.name and rel.type == "remixer":
            remixers.append(rel.artist.name)
        if rel.work is not None and rel.type == "performance":
            works.append(rel.work)
            work_languages.extend(rel.work.languages)
            if rel.work.language:
                work_languages.append(rel.work.language)
            for wrel in rel.work.relations:
                if wrel.artist is None or not wrel.artist.name:
                    continue
                if wrel.type in _ARRANGER_REL_TYPES:
                    roles.arrangers.append(wrel.artist.name)
                elif wrel.type == "composer":
                    composers.append(wrel.artist.name)
                    if wrel.artist.sort_name:
                        composer_sorts.append(wrel.artist.sort_name)
                elif wrel.type == "lyricist":
                    lyricists.append(wrel.artist.name)
    last_work = works[-1] if works else None
    parsed = Track(
        medium=medium.position,
        position=track.position,
        title=track.title,
        length_ms=track.length,
        recording_id=rec.id,
        credit=_credit(track.artist_credit),
        media=medium.format,
        release_track_id=track.id or None,
        disctitle=disctitle,
        track_alt=track.number or None,
        isrc=";".join(rec.isrcs) or None,
        work=(last_work.title or None) if last_work else None,
        work_id=(last_work.id or None) if last_work else None,
        work_disambiguation=(last_work.disambiguation or None) if last_work else None,
        arrangers=tuple(dict.fromkeys((*roles.arrangers, *release_roles.arrangers))),
        composers=tuple(dict.fromkeys(composers)),
        composer_sort=", ".join(dict.fromkeys(composer_sorts)) or None,
        lyricists=tuple(dict.fromkeys(lyricists)),
        remixers=tuple(dict.fromkeys(remixers)),
        producers=tuple(dict.fromkeys((*roles.producers, *release_roles.producers))),
        conductors=tuple(dict.fromkeys((*roles.conductors, *release_roles.conductors))),
        engineers=tuple(dict.fromkeys((*roles.engineers, *release_roles.engineers))),
        mixers=tuple(dict.fromkeys((*roles.mixers, *release_roles.mixers))),
        directors=tuple(dict.fromkeys((*roles.directors, *release_roles.directors))),
        performers=tuple(dict.fromkeys((*roles.performers, *release_roles.performers))),
        genres=_genres(rec.genres),
    )
    return parsed, work_languages


class _WireBrowse(_Wire):
    release_count: int = Field(alias="release-count")
    releases: list[_WireRelease]


class _WireSearchRelease(_Credited):
    id: str
    score: int = 0
    status: str | None = None
    date: str | None = None
    release_group: _WireReleaseGroup | None = Field(default=None, alias="release-group")


class _WireSearchPage(_Wire):
    count: int = 0
    """Matches in all, across pages."""

    @property
    def size(self) -> int:
        """Matches on this page."""
        raise NotImplementedError


class _WireReleaseSearch(_WireSearchPage):
    releases: list[_WireSearchRelease] = Field(
        default_factory=lambda: cast(list[_WireSearchRelease], [])
    )

    @property
    def size(self) -> int:
        return len(self.releases)


class _WireRecording(_Credited):
    id: str
    title: str
    score: int = 0
    disambiguation: str | None = None
    releases: list[_WireSearchRelease] = Field(
        default_factory=lambda: cast(list[_WireSearchRelease], [])
    )


class _WireRecordingSearch(_WireSearchPage):
    recordings: list[_WireRecording] = Field(default_factory=lambda: cast(list[_WireRecording], []))

    @property
    def size(self) -> int:
        return len(self.recordings)


class _WireFoundArtist(_Wire):
    id: str
    name: str
    score: int = 0


class _WireArtistSearch(_Wire):
    artists: list[_WireFoundArtist] = Field(
        default_factory=lambda: cast(list[_WireFoundArtist], [])
    )


class _WireBrowsedGroup(_WireReleaseGroup, _Credited):
    pass


class _WireReleaseGroupBrowse(_Wire):
    release_group_count: int = Field(alias="release-group-count")
    release_groups: list[_WireBrowsedGroup] = Field(alias="release-groups")
