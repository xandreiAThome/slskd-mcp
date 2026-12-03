"""The duplicate check: the Library index (the OpenSubsonic server), then slskd-mcp's own
Downloads and Flags. See docs/spec/duplicates.md."""

from slskd_mcp.duplicates._check import LibraryIndexPort, check, in_library

__all__ = ["LibraryIndexPort", "check", "in_library"]
