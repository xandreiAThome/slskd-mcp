"""Config types. Sections forbid unknown keys; cross-key rules are checked in `_load`."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Annotated, Any

from platformdirs import user_data_path
from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from slskd_mcp.domain import QualityTier

APP_NAME = "slskd-mcp"

DEFAULT_QUALITY = (QualityTier.FLAC, QualityTier.FLAC_24, QualityTier.MP3_320, QualityTier.MP3_V0)


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SlskdConfig(_Section):
    url: str
    api_key: str = Field(default="", repr=False)


class OpenSubsonicConfig(_Section):
    """The OpenSubsonic server that is the Library index. Read-only."""

    url: str
    user: str = ""
    password: str = Field(default="", repr=False)
    """Sent as a salted token, or hex-encoded when the server refuses tokens."""
    token: str = Field(default="", repr=False)
    """An OpenSubsonic API key (`apiKeyAuthentication`), sent instead of user and password."""


class PathsConfig(_Section):
    slskd_downloads: str
    """slskd's downloads directory, as seen from the MCP host."""
    ready: str | None = None
    """Where tagged, renamed Releases land. Defaults to `<slskd_downloads>/ready`."""
    staging_subdir: str = "slskd-mcp"


class MusicBrainzConfig(_Section):
    contact: str = ""
    thin_genre_max: int = Field(default=1, ge=0)
    preferred_countries: tuple[str, ...] = ("XW",)


class DiscogsConfig(_Section):
    token: str = Field(default="", repr=False)
    """A personal access token; without one, Discogs is never called."""


_DURATION = re.compile(r"^\s*(\d+)\s*([smhd])\s*$")
_UNIT_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def seconds(duration: str) -> int:
    """A duration such as `'30m'` or `'6h'`, in seconds."""
    match = _DURATION.match(duration)
    if match is None:
        raise ValueError("a duration such as '45s', '30m', '6h' or '2d'")
    return int(match.group(1)) * _UNIT_SECONDS[match.group(2)]


def _duration(value: str) -> str:
    seconds(value)
    return value


Duration = Annotated[str, AfterValidator(_duration)]


class DownloadConfig(_Section):
    quality: tuple[QualityTier, ...] = Field(default=DEFAULT_QUALITY, min_length=1)
    duration_tolerance: int = Field(default=5, ge=0)
    shortlist_size: int = Field(default=5, ge=1)
    stall_after: Duration = "30m"
    """Started, but no bytes moving for this long: stalled."""
    queue_stall_after: Duration = "6h"
    """Still queued remotely, never started, for this long: stalled."""
    retry_failed_files: int = Field(default=1, ge=0)
    max_fallbacks: int = Field(default=3, ge=0)
    """Candidates that may fail for a Release before it is Unavailable."""

    @property
    def stall_after_s(self) -> int:
        return seconds(self.stall_after)

    @property
    def queue_stall_after_s(self) -> int:
        return seconds(self.queue_stall_after)


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    data_dir: str | None = None
    auto_download: bool = False
    slskd: SlskdConfig
    paths: PathsConfig
    musicbrainz: MusicBrainzConfig = MusicBrainzConfig()
    opensubsonic: OpenSubsonicConfig
    download: DownloadConfig = DownloadConfig()
    discogs: DiscogsConfig = DiscogsConfig()
    beets: dict[str, Any] = Field(default_factory=lambda: dict[str, Any]())
    """Passed through to the generated beets config, minus the keys slskd-mcp owns."""

    @property
    def slskd_downloads(self) -> Path:
        """slskd's downloads directory, as seen from the MCP host."""
        return _host_path(self.paths.slskd_downloads)

    @property
    def ready(self) -> Path:
        """The Ready folder on the MCP host: where tagged, renamed Releases land."""
        if self.paths.ready:
            return _host_path(self.paths.ready)
        return self.slskd_downloads / "ready"

    @property
    def data_folder(self) -> Path:
        """state.db lives here. On the MCP host, never the Library."""
        if self.data_dir:
            return _host_path(self.data_dir)
        return user_data_path(APP_NAME, appauthor=False)

    @property
    def state_db(self) -> Path:
        return self.data_folder / "state.db"

    @property
    def staging(self) -> Path:
        """The Staging folder on the MCP host."""
        return self.slskd_downloads / self.paths.staging_subdir


def _host_path(configured: str) -> Path:
    """A configured path on the MCP host, absolute: `~` expanded, symlinks followed."""
    return Path(configured).expanduser().resolve()
