"""The duplicate check: the Library index (the OpenSubsonic server), the Ready folder, and
slskd-mcp's own Downloads and Flags. See docs/spec/duplicates.md."""

from slskd_mcp.duplicates._check import LibraryIndexPort, check, in_library, in_ready

__all__ = ["LibraryIndexPort", "check", "in_library", "in_ready"]
