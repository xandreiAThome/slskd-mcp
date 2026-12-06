"""OpenSubsonic client: the Library index (read-only).

Standard Subsonic auth with `f=json`. No server is trusted on `path`, the `openSubsonic` flag or
its version for what it can do: `probe` finds out.
"""

from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass, replace

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from slskd_mcp.clients.http import async_client
from slskd_mcp.domain import IndexCapabilities, IndexedRelease, IndexedTrack, IndexHits, IndexMode
from slskd_mcp.errors import AuthRejected, ServiceUnavailable

API_VERSION = "1.16.1"
CLIENT_NAME = "slskd-mcp"

# Subsonic error codes (https://opensubsonic.netlify.app/docs/responses/error/).
_TOKEN_AUTH_UNSUPPORTED = 41
_AUTH_CODES = frozenset({40, 42, 43, 44, 50})
_NOT_FOUND = 70

PROBE_SAMPLE = 50
"""Albums sampled by the capability probe."""
SEARCH_COUNT = 20
"""Releases, and Tracks, one search returns at most."""


class _NotFound(Exception):
    """The server answered error 70: the thing asked for doesn't exist."""


@dataclass(frozen=True)
class ServerInfo:
    """What the server says about itself. Reported, never relied on."""

    open_subsonic: bool
    server_type: str | None
    server_version: str | None
    extensions: tuple[str, ...]


class Subsonic:
    def __init__(self, http: httpx.AsyncClient, *, user: str, password: str, token: str) -> None:
        self._http = http
        self._user = user
        self._password = password
        self._token = token
        self._hex_password = False
        self._capabilities: IndexCapabilities | None = None

    @classmethod
    def create(
        cls,
        *,
        url: str,
        user: str,
        password: str,
        token: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> Subsonic:
        base = url.rstrip("/") + "/rest"
        return cls(
            async_client(base, transport=transport), user=user, password=password, token=token
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    # --- Server -----------------------------------------------------------------

    async def server_info(self) -> ServerInfo:
        """Reachable and credentials accepted (`ping`), and the OpenSubsonic extensions."""
        ping = await self._get("ping")
        extensions: tuple[str, ...] = ()
        if ping.open_subsonic:
            body = await self._get("getOpenSubsonicExtensions")
            extensions = tuple(e.name for e in body.open_subsonic_extensions)
        return ServerInfo(
            open_subsonic=ping.open_subsonic,
            server_type=ping.type,
            server_version=ping.server_version,
            extensions=extensions,
        )

    # --- Library index ----------------------------------------------------------

    async def search(self, query: str) -> IndexHits:
        """`search3` for Releases and Tracks: text, or a MusicBrainz ID on the fast path."""
        body = await self._get(
            "search3",
            query=query,
            artistCount=0,
            albumCount=SEARCH_COUNT,
            songCount=SEARCH_COUNT,
        )
        found = body.search_result3 or _WireSearchResult()
        return IndexHits(
            releases=tuple(a.to_domain() for a in found.album),
            tracks=tuple(s.to_domain() for s in found.song),
        )

    async def album_tracks(self, album_id: str) -> tuple[IndexedTrack, ...] | None:
        """The Tracks on one of the server's albums, or None when the server doesn't know it."""
        try:
            body = await self._get("getAlbum", id=album_id)
        except _NotFound:
            return None
        if body.album is None:
            return None
        return tuple(s.to_domain() for s in body.album.song)

    # --- Capability probe -------------------------------------------------------

    async def capabilities(self) -> IndexCapabilities:
        """The capability probe's outcome, probed on first use and then reused.

        An empty Library is probed again next time: there was nothing to learn from.
        """
        if self._capabilities is None:
            return await self.probe()
        return self._capabilities

    async def probe(self) -> IndexCapabilities:
        """Sample albums for MusicBrainz IDs, then see whether `search3` finds one by its ID.

        Never decided by the `openSubsonic` flag or the server version. `capabilities` reuses
        the outcome.
        """
        body = await self._get("getAlbumList2", type="random", size=PROBE_SAMPLE)
        sample = [a.to_domain() for a in (body.album_list2 or _WireAlbumList()).album]
        with_ids = [a for a in sample if a.release_id]
        probed = IndexCapabilities(
            mode=IndexMode.NAME_ONLY, sampled=len(sample), with_release_id=len(with_ids)
        )
        if with_ids:
            probed = await self._probe_ids(with_ids[0], probed)
        self._capabilities = probed if probed.sampled else None
        return probed

    async def _probe_ids(
        self, album: IndexedRelease, probed: IndexCapabilities
    ) -> IndexCapabilities:
        hits = await self.search(album.release_id or "")
        if not any(r.release_id == album.release_id for r in hits.releases):
            return replace(probed, mode=IndexMode.PORTABLE)
        tracks = await self.album_tracks(album.id) or ()
        recording = next((t.recording_id for t in tracks if t.recording_id), None)
        found = recording is not None and any(
            t.recording_id == recording for t in (await self.search(recording)).tracks
        )
        return replace(probed, mode=IndexMode.FAST, recording_id_search=found)

    # --- Plumbing ---------------------------------------------------------------

    async def _get(self, endpoint: str, **params: str | int) -> _WireResponse:
        response = await self._send(endpoint, params)
        error = response.error
        if error is not None and error.code == _TOKEN_AUTH_UNSUPPORTED and not self._token:
            # LDAP users and servers that store hashed passwords can't check a token.
            self._hex_password = True
            response = await self._send(endpoint, params)
            error = response.error
        if error is not None:
            if error.code == _NOT_FOUND:
                raise _NotFound(endpoint)
            if error.code in _AUTH_CODES:
                raise AuthRejected("opensubsonic", f"error {error.code}: {error.message}")
            raise ServiceUnavailable(
                "opensubsonic", f"error {error.code} from {endpoint}: {error.message}"
            )
        return response

    async def _send(self, endpoint: str, params: dict[str, str | int]) -> _WireResponse:
        query: dict[str, str | int] = {"v": API_VERSION, "c": CLIENT_NAME, "f": "json"}
        query.update(self._auth())
        query.update(params)
        try:
            response = await self._http.get(f"/{endpoint}.view", params=query)
        except httpx.HTTPError as e:
            raise ServiceUnavailable(
                "opensubsonic", f"can't reach the OpenSubsonic server ({type(e).__name__})"
            ) from e
        if response.status_code in (401, 403):
            raise AuthRejected("opensubsonic", f"{response.status_code}: credentials not accepted")
        if response.is_error:
            raise ServiceUnavailable("opensubsonic", f"HTTP {response.status_code} from {endpoint}")
        try:
            return _WireEnvelope.model_validate(response.json()).subsonic_response
        except (ValueError, ValidationError) as e:
            raise ServiceUnavailable(
                "opensubsonic", f"{endpoint} didn't answer as a Subsonic server"
            ) from e

    def _auth(self) -> dict[str, str]:
        if self._token:
            return {"apiKey": self._token}
        if self._hex_password:
            return {"u": self._user, "p": "enc:" + self._password.encode().hex()}
        salt = secrets.token_hex(8)
        token = hashlib.md5((self._password + salt).encode()).hexdigest()
        return {"u": self._user, "t": token, "s": salt}


# --- Wire models: raw JSON stays inside this module ------------------------------


class _Wire(BaseModel):
    model_config = ConfigDict(extra="ignore", populate_by_name=True)


class _WireError(_Wire):
    code: int
    message: str = ""


class _WireExtension(_Wire):
    name: str


def _id_or_none(value: object) -> object:
    """Servers send "" for a missing MusicBrainz ID."""
    return value or None


class _WireSong(_Wire):
    id: str
    title: str = ""
    artist: str = ""
    album: str = ""
    album_id: str | None = Field(default=None, alias="albumId")
    music_brainz_id: str | None = Field(default=None, alias="musicBrainzId")
    path: str | None = None

    _blank_is_none = field_validator("music_brainz_id", "path", "album_id", mode="before")(
        _id_or_none
    )

    def to_domain(self) -> IndexedTrack:
        return IndexedTrack(
            id=self.id,
            title=self.title,
            artist=self.artist,
            album_id=self.album_id,
            album=self.album,
            recording_id=self.music_brainz_id,
            path=self.path,
        )


class _WireAlbum(_Wire):
    id: str
    name: str = ""
    artist: str = ""
    year: int | None = None
    music_brainz_id: str | None = Field(default=None, alias="musicBrainzId")
    path: str | None = None
    song_count: int | None = Field(default=None, alias="songCount")
    song: list[_WireSong] = Field(default_factory=lambda: list[_WireSong]())

    _blank_is_none = field_validator("music_brainz_id", "path", "year", mode="before")(_id_or_none)

    def to_domain(self) -> IndexedRelease:
        return IndexedRelease(
            id=self.id,
            title=self.name,
            artist=self.artist,
            release_id=self.music_brainz_id,
            year=self.year,
            path=self.path,
            track_count=self.song_count,
        )


class _WireAlbumList(_Wire):
    album: list[_WireAlbum] = Field(default_factory=lambda: list[_WireAlbum]())


class _WireSearchResult(_Wire):
    album: list[_WireAlbum] = Field(default_factory=lambda: list[_WireAlbum]())
    song: list[_WireSong] = Field(default_factory=lambda: list[_WireSong]())


class _WireResponse(_Wire):
    status: str
    album_list2: _WireAlbumList | None = Field(default=None, alias="albumList2")
    search_result3: _WireSearchResult | None = Field(default=None, alias="searchResult3")
    album: _WireAlbum | None = None
    type: str | None = None
    server_version: str | None = Field(default=None, alias="serverVersion")
    open_subsonic: bool = Field(default=False, alias="openSubsonic")
    error: _WireError | None = None
    open_subsonic_extensions: list[_WireExtension] = Field(
        default_factory=lambda: list[_WireExtension](), alias="openSubsonicExtensions"
    )


class _WireEnvelope(_Wire):
    subsonic_response: _WireResponse = Field(alias="subsonic-response")
