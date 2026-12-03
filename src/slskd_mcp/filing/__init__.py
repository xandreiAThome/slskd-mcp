"""Tag and file Downloads into the Library with embedded beets. The only module importing beets."""

from slskd_mcp.filing._beets import target_folder
from slskd_mcp.filing._filer import Filer
from slskd_mcp.filing._layout import paths_config
from slskd_mcp.filing._results import (
    AlreadyFiled,
    Filed,
    FiledFile,
    PathCollision,
    ToFile,
    WeakMatch,
)

__all__ = [
    "AlreadyFiled",
    "Filed",
    "FiledFile",
    "Filer",
    "PathCollision",
    "ToFile",
    "WeakMatch",
    "paths_config",
    "target_folder",
]
