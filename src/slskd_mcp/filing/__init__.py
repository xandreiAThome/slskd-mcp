"""Tag and file Downloads into the Library with embedded beets. The only module importing beets."""

from slskd_mcp.filing._filer import Filer
from slskd_mcp.filing._layout import paths_config
from slskd_mcp.filing._results import Filed, FiledFile, PathCollision, WeakMatch

__all__ = ["Filed", "FiledFile", "Filer", "PathCollision", "WeakMatch", "paths_config"]
