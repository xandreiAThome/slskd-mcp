"""Tag and file Downloads into the Library with embedded beets. The only module importing beets."""

from slskd_mcp.filing._beets import example_paths, target_folder
from slskd_mcp.filing._filer import Filer
from slskd_mcp.filing._layout import beets_export, paths_config
from slskd_mcp.filing._results import (
    AlreadyFiled,
    Filed,
    FiledFile,
    PathCollision,
    ToFile,
    WeakMatch,
)
from slskd_mcp.filing._suggest import LayoutSuggestion, suggest_layout

__all__ = [
    "AlreadyFiled",
    "Filed",
    "FiledFile",
    "Filer",
    "LayoutSuggestion",
    "PathCollision",
    "ToFile",
    "WeakMatch",
    "beets_export",
    "example_paths",
    "paths_config",
    "suggest_layout",
    "target_folder",
]
