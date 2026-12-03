"""state.db: Download records, Flags, Unavailables and genre overrides, migrated at server start.
Plus the learned genre mappings, a file of their own beside it."""

from slskd_mcp.state._learned import LearnedGenres
from slskd_mcp.state._migrate import MIGRATIONS, check_openable
from slskd_mcp.state._store import Store

__all__ = ["MIGRATIONS", "LearnedGenres", "Store", "check_openable"]
