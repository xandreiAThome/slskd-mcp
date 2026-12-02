"""MusicBrainz web service client: one serialized queue at ≥ 1 s spacing, backoff on 503."""

from __future__ import annotations

from typing import Any, cast

import httpx
from pydantic import BaseModel, ConfigDict, Field

from slskd_mcp.clients.http import Throttle, async_client, backoff_delays, user_agent
from slskd_mcp.domain import ArtistCredit, Clock, CreditedArtist, Release, Track
from slskd_mcp.errors import ServiceUnavailable

BASE_URL = "https://musicbrainz.org/ws/2"
MIN_INTERVAL = 1.0
RETRY_DELAYS = backoff_delays(2.0, 5)  # 2, 4, 8, 16, 32 s
PAGE_SIZE = 100

_LOOKUP_INC = "artist-credits recordings media release-groups genres labels"
_BROWSE_INC = "artist-credits media recordings"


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

    async def lookup_release(self, mbid: str) -> Release | None:
        """The Release with its tracklist, or None when the MBID is unknown or malformed."""
        response = await self._get(f"/release/{mbid}", {"inc": _LOOKUP_INC})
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

    async def _get(self, path: str, params: dict[str, str]) -> httpx.Response:
        params = {**params, "fmt": "json"}
        async with self._throttle.lock:
            await self._throttle.wait_turn()
            response = await self._send(path, params)
            for delay in RETRY_DELAYS:
                if response.status_code != 503:
                    return response
                await self._throttle.wait_turn(extra_delay=delay)
                response = await self._send(path, params)
        if response.status_code == 503:
            raise ServiceUnavailable("musicbrainz", "busy: still answering 503 after backing off")
        return response

    async def _send(self, path: str, params: dict[str, str]) -> httpx.Response:
        try:
            return await self._http.get(path, params=params)
        except httpx.HTTPError as e:
            raise ServiceUnavailable("musicbrainz", f"request failed: {type(e).__name__}") from e


def _raise_for_status(response: httpx.Response) -> None:
    if response.is_error:
        raise ServiceUnavailable("musicbrainz", f"HTTP {response.status_code}")


# --- Wire models: raw JSON stays inside this module ----------------------------


class _Wire(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)


class _WireArtist(_Wire):
    id: str
    sort_name: str = Field(alias="sort-name")


class _WireCredit(_Wire):
    name: str
    joinphrase: str = ""
    artist: _WireArtist | None = None


def _credit(credits: list[_WireCredit]) -> ArtistCredit | None:
    artists = tuple(
        CreditedArtist(c.artist.id, c.name, c.artist.sort_name, c.joinphrase)
        for c in credits
        if c.artist is not None
    )
    return ArtistCredit(artists) if artists and len(artists) == len(credits) else None


class _WireTrack(_Wire):
    position: int
    title: str
    length: int | None = None
    recording: dict[str, Any] = Field(default_factory=lambda: cast(dict[str, Any], {}))
    artist_credit: list[_WireCredit] = Field(
        default_factory=lambda: cast(list[_WireCredit], []), alias="artist-credit"
    )


class _WireMedium(_Wire):
    position: int
    format: str | None = None
    tracks: list[_WireTrack] = Field(default_factory=lambda: cast(list[_WireTrack], []))


class _WireReleaseGroup(_Wire):
    id: str
    first_release_date: str | None = Field(default=None, alias="first-release-date")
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


NO_LABEL = "[no label]"
"""MusicBrainz's special label for a self-release: not a label name for the tags."""


class _WireRelease(_Wire):
    id: str
    title: str
    date: str | None = None
    country: str | None = None
    status: str | None = None
    barcode: str | None = None
    artist_credit: list[_WireCredit] = Field(
        default_factory=lambda: cast(list[_WireCredit], []), alias="artist-credit"
    )
    release_group: _WireReleaseGroup | None = Field(default=None, alias="release-group")
    media: list[_WireMedium] = Field(default_factory=lambda: cast(list[_WireMedium], []))
    label_info: list[_WireLabelInfo] = Field(
        default_factory=lambda: cast(list[_WireLabelInfo], []), alias="label-info"
    )
    text_representation: _WireTextRepresentation = Field(
        default_factory=_WireTextRepresentation, alias="text-representation"
    )

    def to_domain(self, release_group_id: str | None) -> Release:
        group = self.release_group
        group_id = release_group_id or (group.id if group else "")
        tracks = tuple(
            Track(
                medium=medium.position,
                position=track.position,
                title=track.title,
                length_ms=track.length,
                recording_id=str(track.recording.get("id", "")),
                credit=_credit(track.artist_credit),
                media=medium.format,
            )
            for medium in sorted(self.media, key=lambda m: m.position)
            for track in sorted(medium.tracks, key=lambda t: t.position)
        )
        # Like beets' own MusicBrainz plugin: the first label and its catalogue number.
        first_label = self.label_info[0] if self.label_info else None
        label = first_label.label.name if first_label and first_label.label else None
        return Release(
            id=self.id,
            title=self.title,
            artist="".join(c.name + c.joinphrase for c in self.artist_credit),
            date=self.date or None,
            country=self.country,
            release_group_id=group_id,
            medium_count=len(self.media),
            tracks=tracks,
            original_date=(group.first_release_date or None) if group else None,
            credit=_credit(self.artist_credit),
            label=label if label != NO_LABEL else None,
            catalog_number=(first_label.catalog_number or None) if first_label else None,
            primary_type=group.primary_type if group else None,
            secondary_types=tuple(group.secondary_types) if group else (),
            status=self.status or None,
            barcode=self.barcode or None,
            script=self.text_representation.script,
            language=self.text_representation.language,
        )


class _WireBrowse(_Wire):
    release_count: int = Field(alias="release-count")
    releases: list[_WireRelease]
