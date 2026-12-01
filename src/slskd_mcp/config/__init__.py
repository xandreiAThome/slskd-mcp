"""Load and validate the TOML config."""

from slskd_mcp.config._load import default_config_path, load
from slskd_mcp.config._models import (
    Config,
    DownloadConfig,
    MusicBrainzConfig,
    PathsConfig,
    SlskdConfig,
)

__all__ = [
    "Config",
    "DownloadConfig",
    "MusicBrainzConfig",
    "PathsConfig",
    "SlskdConfig",
    "default_config_path",
    "load",
]
