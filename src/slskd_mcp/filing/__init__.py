"""Tag and move Downloads into the Ready folder with embedded beets.

The only module importing beets.
"""

from slskd_mcp.filing._beets import (
    scan_ready,
    target_folder,
)
from slskd_mcp.filing._filer import Filer
from slskd_mcp.filing._layout import READY_PATH_FORMAT, paths_config
from slskd_mcp.filing._results import (
    Filed,
    FiledFile,
    PathCollision,
    StagedFolder,
    ToFile,
    WeakMatch,
)

__all__ = [
    "READY_PATH_FORMAT",
    "Filed",
    "FiledFile",
    "Filer",
    "PathCollision",
    "StagedFolder",
    "ToFile",
    "WeakMatch",
    "paths_config",
    "scan_ready",
    "target_folder",
]
