"""Config types. Sections forbid unknown keys; full validation comes with a later ticket."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from platformdirs import user_data_path
from pydantic import BaseModel, ConfigDict, Field

from slskd_mcp.domain import Layout, QualityTier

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
    library: str
    staging_subdir: str = "slskd-mcp"


class MusicBrainzConfig(_Section):
    contact: str = ""
    thin_genre_votes: int = 2


class DownloadConfig(_Section):
    quality: tuple[QualityTier, ...] = Field(default=DEFAULT_QUALITY, min_length=1)
    duration_tolerance: int = Field(default=5, ge=0)
    shortlist_size: int = Field(default=5, ge=1)
    stall_after: str = "30m"
    queue_stall_after: str = "6h"
    retry_failed_files: int = Field(default=1, ge=0)
    max_fallbacks: int = Field(default=3, ge=0)


class LayoutCustomConfig(_Section):
    format: str = ""
    """A raw beets path format, used only when `layout = 'custom'`."""


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    data_dir: str | None = None
    layout: Layout = Layout.GENRE_ARTIST_ALBUM_YEAR
    auto_download: bool = False
    slskd: SlskdConfig
    paths: PathsConfig
    musicbrainz: MusicBrainzConfig = MusicBrainzConfig()
    opensubsonic: OpenSubsonicConfig
    download: DownloadConfig = DownloadConfig()
    # Sections this slice doesn't read yet. Declared so a full config file loads; their keys
    # are typed when the slice that reads them lands (full validation: #26).
    discogs: dict[str, object] | None = None
    layout_custom: LayoutCustomConfig | None = None
    genres: dict[str, list[str]] | None = None
    """Top-level genre → the MusicBrainz genres under it. Replaces the shipped table."""
    beets: dict[str, Any] = Field(default_factory=lambda: dict[str, Any]())
    """Passed through to the generated beets config, minus the keys slskd-mcp owns."""

    @property
    def slskd_downloads(self) -> Path:
        """slskd's downloads directory, as seen from the MCP host."""
        return _host_path(self.paths.slskd_downloads)

    @property
    def library(self) -> Path:
        return _host_path(self.paths.library)

    @property
    def data_folder(self) -> Path:
        """state.db, beets.db and the generated beets config. On the MCP host, never the Library."""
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
