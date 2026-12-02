"""Config types. Sections forbid unknown keys; full validation comes with a later ticket."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from slskd_mcp.domain import QualityTier

DEFAULT_QUALITY = (QualityTier.FLAC, QualityTier.FLAC_24, QualityTier.MP3_320, QualityTier.MP3_V0)


class _Section(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SlskdConfig(_Section):
    url: str
    api_key: str = Field(default="", repr=False)


class PathsConfig(_Section):
    slskd_downloads: str
    """slskd's downloads directory, as seen from the MCP host."""
    library: str | None = None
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


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    data_dir: str | None = None
    layout: str = "genre-artist-album-year"
    auto_download: bool = False
    slskd: SlskdConfig
    paths: PathsConfig
    musicbrainz: MusicBrainzConfig = MusicBrainzConfig()
    download: DownloadConfig = DownloadConfig()
    # Sections this slice doesn't read yet. Declared so a full config file loads; their keys
    # are typed when the slice that reads them lands (full validation: #26).
    opensubsonic: dict[str, object] | None = None
    discogs: dict[str, object] | None = None
    layout_custom: dict[str, object] | None = None
    genres: dict[str, object] | None = None
    beets: dict[str, object] | None = None

    @property
    def slskd_downloads(self) -> Path:
        """slskd's downloads directory, as seen from the MCP host."""
        return Path(self.paths.slskd_downloads)

    @property
    def staging(self) -> Path:
        """The Staging folder on the MCP host."""
        return self.slskd_downloads / self.paths.staging_subdir
