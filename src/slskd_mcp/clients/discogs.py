"""Discogs API client: optional proof that a Release exists elsewhere, and a genre source.

Token-only: every call carries the user's personal access token (Discogs rejects
unauthenticated calls). At most 60 requests a minute, so one a second from this process.
"""

from __future__ import annotations

import httpx
from pydantic import BaseModel, ConfigDict, Field

from slskd_mcp.clients.http import Throttle, async_client
from slskd_mcp.domain import Clock, DiscogsHit, SearchTerms
from slskd_mcp.errors import AuthRejected, ServiceUnavailable

BASE_URL = "https://api.discogs.com"
MIN_INTERVAL = 1.0
"""Seconds between requests: Discogs allows 60 a minute with a token."""
PER_PAGE = 10
"""Enough to get past a few unofficial results; one page is all an existence check needs."""
_UNOFFICIAL = "Unofficial Release"


class Discogs:
    def __init__(self, http: httpx.AsyncClient, clock: Clock) -> None:
        self._http = http
        self._throttle = Throttle(clock, MIN_INTERVAL)

    @classmethod
    def create(
        cls,
        *,
        token: str,
        clock: Clock,
        transport: httpx.AsyncBaseTransport | None = None,
        base_url: str = BASE_URL,
    ) -> Discogs:
        # The header, not `?token=`, keeps the token out of URLs and logs.
        http = async_client(
            base_url,
            headers={"Authorization": f"Discogs token={token}", "Accept": "application/json"},
            transport=transport,
        )
        return cls(http, clock)

    async def aclose(self) -> None:
        await self._http.aclose()

    async def find(self, terms: SearchTerms) -> DiscogsHit | None:
        """The first official Discogs match for `terms`: masters first, then releases (many
        singles and small-label releases have no master). A Track is searched for in
        tracklists. A master hit points at its main release, the URL MusicBrainz's import
        tools take. None when nothing official matches."""
        params = _search_params(terms)
        master = await self._first_official({**params, "type": "master"})
        if master is not None:
            detail = _WireMaster.model_validate(await self._get(f"/masters/{master.id}"))
            return master.to_hit(str(detail.main_release), master_id=str(master.id))
        release = await self._first_official({**params, "type": "release"})
        return release.to_hit(str(release.id), master_id=None) if release else None

    async def _first_official(self, params: dict[str, str]) -> _WireResult | None:
        page = _WireSearch.model_validate(await self._get("/database/search", params))
        return next((r for r in page.results if _UNOFFICIAL not in r.format), None)

    async def _get(self, path: str, params: dict[str, str] | None = None) -> object:
        async with self._throttle.lock:
            await self._throttle.wait_turn()
            try:
                response = await self._http.get(path, params=params)
            except httpx.HTTPError as e:
                raise ServiceUnavailable("discogs", f"request failed: {type(e).__name__}") from e
        if response.status_code in (401, 403):
            raise AuthRejected("discogs", "the token was rejected; check discogs.token")
        if response.status_code == 429:
            raise ServiceUnavailable("discogs", "rate limited: over 60 requests a minute")
        if response.is_error:
            raise ServiceUnavailable("discogs", f"HTTP {response.status_code}")
        return response.json()


def _search_params(terms: SearchTerms) -> dict[str, str]:
    params = {"per_page": str(PER_PAGE)}
    if terms.artist:
        params["artist"] = terms.artist
    if terms.track:
        params["track"] = terms.track
    elif terms.release:
        params["release_title"] = terms.release
    if terms.query:
        params["q"] = terms.query
    return params


# --- Wire types ------------------------------------------------------------------------


class _Wire(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


class _WireResult(_Wire):
    id: int
    title: str = ""
    year: str | None = None
    country: str | None = None
    format: tuple[str, ...] = ()
    label: tuple[str, ...] = ()
    catno: str | None = None
    genre: tuple[str, ...] = ()
    style: tuple[str, ...] = ()

    def to_hit(self, release_id: str, *, master_id: str | None) -> DiscogsHit:
        return DiscogsHit(
            release_id=release_id,
            title=self.title,
            year=self.year or None,
            country=self.country or None,
            formats=self.format,
            label=self.label[0] if self.label else None,
            catalog_number=self.catno or None,
            master_id=master_id,
            genres=self.genre,
            styles=self.style,
        )


class _WireSearch(_Wire):
    results: tuple[_WireResult, ...] = Field(default_factory=tuple)


class _WireMaster(_Wire):
    main_release: int
