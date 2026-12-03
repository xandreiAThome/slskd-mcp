"""Load and validate the TOML config."""

from slskd_mcp.config._load import default_config_path, load
from slskd_mcp.config._models import (
    Config,
    DiscogsConfig,
    DownloadConfig,
    LayoutCustomConfig,
    MusicBrainzConfig,
    OpenSubsonicConfig,
    PathsConfig,
    SlskdConfig,
)
from slskd_mcp.config._retired import RETIRED, Retired
from slskd_mcp.config._template import CONFIG_TEMPLATE
from slskd_mcp.config._watch import ConfigWatcher
from slskd_mcp.config._write import write_layout

__all__ = [
    "CONFIG_TEMPLATE",
    "RETIRED",
    "Config",
    "ConfigWatcher",
    "DiscogsConfig",
    "DownloadConfig",
    "LayoutCustomConfig",
    "MusicBrainzConfig",
    "OpenSubsonicConfig",
    "PathsConfig",
    "Retired",
    "SlskdConfig",
    "default_config_path",
    "load",
    "write_layout",
]
