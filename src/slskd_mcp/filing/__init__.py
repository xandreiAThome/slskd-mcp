"""Tag and move Downloads into the Ready folder with embedded beets.

The only module importing beets.
"""

from slskd_mcp.filing._beets import (
    embedded_release_id,
    has_audio_files,
    scan_ready,
    staged_audio_durations,
    target_folder,
)
from slskd_mcp.filing._filer import Filer
from slskd_mcp.filing._layout import READY_PATH_FORMAT, paths_config
from slskd_mcp.filing._results import (
    Filed,
    FiledFile,
    PathCollision,
    ToFile,
    WeakMatch,
)

__all__ = [
    "READY_PATH_FORMAT",
    "Filed",
    "FiledFile",
    "Filer",
    "PathCollision",
    "ToFile",
    "WeakMatch",
    "embedded_release_id",
    "has_audio_files",
    "paths_config",
    "scan_ready",
    "staged_audio_durations",
    "target_folder",
]
